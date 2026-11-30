"""Geräte-Routen des Panels (admin_main.py und docker/src/admin/server.py): Die Funktionen werden direkt aufgerufen, ohne
Anmeldung. Anmeldung, CSRF und Herkunft bleiben unberührt (test_admin.py)."""
from __future__ import annotations

import asyncio
import concurrent.futures
import fcntl
import json
import os
import secrets
import sys
import threading
import time
import unittest
from unittest import mock

from fastapi import HTTPException

from _lade import APP, SRC, lade, temp_ordner

T = temp_ordner("admin-devices")
CONF = T / "nuorb/config"
CONF.mkdir(parents=True)
ENV = {"NUORB_HOME": str(T), "ADMIN_DATA": str(T / "data"), "HERMES_HOME": str(T / "hermes"), "HERMES_BIN": str(T / "fehlt/hermes"),
       "NUORB_UI_SETTINGS": str(CONF / "ui.json"), "ADMIN_CTL_DIR": str(T / "ctl"), "ADMIN_CERTS": str(T / "certs"),
       "NUORB_UI_STATIC": str(T / "static"), "NUORB_STATE": str(T / "nuorb"), "NUORB_STATE_ROOT": str(T)}
MODULE = ("server", "nuorb_common", "tasks_api", "weather_admin")


def lade_panel():
    alt = {m: sys.modules.pop(m, None) for m in MODULE}
    weg = ("NUORB_DIR", "NUORB_HFS_SOCKET")
    with mock.patch.dict(os.environ, {k: v for k, v in os.environ.items() if k not in weg}, clear=True):
        try:
            srv = lade("server", SRC / "admin/server.py", ENV)
            jc = lade("nuorb_common", APP / "nuorb_common.py", ENV)
            return srv, jc, lade("nuorb_admin_main_devices", APP / "admin_main.py", ENV)
        finally:
            for m, mod in alt.items():
                sys.modules.pop(m, None)
                if mod is not None:
                    sys.modules[m] = mod


srv, jc, am = lade_panel()


class Anfrage:
    def __init__(self, body=None):
        self._body, self.headers, self.cookies = body or {}, {"host": "192.168.1.50:8444"}, {}

    async def json(self):
        return self._body


def ruf(fn, *a):
    r = asyncio.run(fn(*a))
    return (200, r) if isinstance(r, dict) else (r.status_code, json.loads(r.body))


class Panel(unittest.TestCase):
    def setUp(self):
        for f in CONF.iterdir():
            f.unlink()
        async def ja():
            return True
        for m, n, v in ((srv, "who", lambda r: "admin"), (srv, "ui_pairing_supported", ja)):
            p = mock.patch.object(m, n, v)
            p.start()
            self.addCleanup(p.stop)

    def test_wartender_proxy_widerruf_laeuft_nach_abbruch_zu_ende(self):
        # Review C4, LLM-Teil (_REVOKE_POOL): der fünfte Widerruf wartet hinter vier hängenden. Wird seine Anfrage
        # abgebrochen, darf er nicht aus der Schlange fallen.
        aufrufe: list = []

        class Get(Anfrage):
            method = "GET"

        async def szenario():
            frei, pool = threading.Event(), concurrent.futures.ThreadPoolExecutor(1, "test-llm-revoke")
            pool.submit(frei.wait, 10)
            with mock.patch.object(am, "_REVOKE_POOL", pool), \
                    mock.patch.object(am.nuorb_llmproxy, "panel_api", lambda *a: aufrufe.append(a) or {}):
                task = asyncio.ensure_future(am._llm_clients_call(Get(), "revoke", "c_1"))
                await asyncio.sleep(0.1)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual(aufrufe, [])                       # noch gesperrt durch den hängenden Auftrag
            frei.set()
            await asyncio.get_running_loop().run_in_executor(None, pool.shutdown)
        asyncio.run(szenario())
        self.assertEqual([a[:3] for a in aufrufe], [("revoke", {}, "c_1")])

    def test_kaputte_liste_ist_nie_leer(self):
        did, _ = jc.add_device("Handy", "android", "192.168.1.50")
        for fall, inhalt in (("fehlt", None), ("kaputt", b"{"), ("Liste", b"[]")):
            with self.subTest(fall=fall):
                jc.DEVICES.unlink(missing_ok=True)
                if inhalt is not None:
                    jc.DEVICES.write_bytes(inhalt)
                codes = jc.PAIRING.read_bytes() if jc.PAIRING.exists() else b""
                for fn, body in ((am.pairing_devices, {}), (am.pairing_new, {}), (am.pairing_revoke, {"id": did}),
                                 (am.pairing_coding, {"id": did, "coding": True, "confirm": True})):
                    st, d = ruf(fn, Anfrage(body))
                    self.assertEqual((st, d.get("code")), (503, "device_store_unavailable"), fn.__name__)
                self.assertEqual(jc.PAIRING.read_bytes() if jc.PAIRING.exists() else b"", codes, "kein unbrauchbarer Code")
                self.assertEqual(srv.phones_summary()["error"], "device_store_unavailable")
                for aufruf in (srv.pairing_devices(), srv.pairing_revoke(Anfrage({"id": did}))):
                    with self.assertRaises(HTTPException) as c:
                        asyncio.run(aufruf)
                    self.assertEqual(c.exception.status_code, 503)
                self.assertEqual(jc.DEVICES.read_bytes() if jc.DEVICES.exists() else None, inhalt, "nichts überschrieben")

    def test_symlink(self):
        did, _ = jc.add_device("Handy", "android", "192.168.1.50")
        jc.DEVICES.rename(CONF / "ziel.json")
        jc.DEVICES.symlink_to(CONF / "ziel.json")
        self.assertEqual(ruf(am.pairing_devices, Anfrage())[0], 503)
        self.assertIn("error", srv.phones_summary())

    def test_liste_voll(self):
        jc.DEVICES.write_text(json.dumps({"_revoked": {f"{i:064x}": {} for i in range(1023)}}))
        st, d = ruf(am.pairing_new, Anfrage())
        self.assertEqual((st, d["code"]), (507, "device_store_full"))

    def test_widerruf_in_beiden_panels_und_anzeige(self):
        nd = jc.nuorb_devices
        for name, fn in (("Image", am.pairing_revoke), ("allein", srv.pairing_revoke)):
            with self.subTest(panel=name):
                did, alt = jc.add_device("Handy", "android", "192.168.1.50")
                neu = secrets.token_urlsafe(32)
                nd.rotation_start(jc.DEVICES, alt, "rot_" + secrets.token_hex(16), neu, nd.sha("n" + name))
                d = ruf(am.pairing_devices, Anfrage())[1]["devices"]
                self.assertEqual([x["id"] for x in d], [did])
                self.assertTrue(d[0]["rotation_started"])
                self.assertFalse({"token", "proof", "rotation", "rotated"} & set(d[0]))
                self.assertNotIn(nd.sha(alt), json.dumps(d))
                self.assertEqual(ruf(fn, Anfrage({"id": did})), (200, {"ok": True}))
                for t in (alt, neu):
                    self.assertEqual(jc.device_auth(t).state, "revoked")
                self.assertEqual(ruf(am.pairing_devices, Anfrage())[1]["devices"], [])
                self.assertEqual(ruf(srv.pairing_devices)[1]["devices"], [])
                self.assertEqual((srv.phones_summary()["paired"], srv.phones_summary()["last"]), (0, None))
                for f in (am.pairing_revoke, srv.pairing_revoke):
                    with self.assertRaises(HTTPException) as c:
                        asyncio.run(f(Anfrage({"id": "_revoked"})))
                    self.assertEqual(c.exception.status_code, 404)
                jc.DEVICES.unlink()
                jc.DEVICES.with_name("devices.json.lock").unlink()

    # ---------------------------------------------------------------- Bündel B4, B8, B9
    def fremde_sperre(self, name="devices.json.lock"):
        """Sperre wie von einem anderen, hängenden Prozess (flock gilt je geöffneter Datei)."""
        fd = os.open(CONF / name, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)

    def kurz(self):
        for m, n in ((jc.nuorb_devices, "LOCK_TIMEOUT"), (srv, "PAIR_LOCK_S")):
            if hasattr(m, n):
                p = mock.patch.object(m, n, 0.4)
                p.start()
                self.addCleanup(p.stop)

    def mit_takt(self, *coros, frist=3.0):
        """Coroutinen ausführen und die längste Pause der Ereignisschleife messen."""
        async def alles():
            pausen, vor = [0.0], [time.monotonic()]

            async def takt():
                while True:
                    await asyncio.sleep(0.02)
                    pausen.append(time.monotonic() - vor[0])
                    vor[0] = time.monotonic()
            t = asyncio.ensure_future(takt())
            try:
                return await asyncio.wait_for(asyncio.gather(*coros, return_exceptions=True), frist), max(pausen)
            finally:
                t.cancel()
        return asyncio.run(alles())

    def loslassen_nach(self, fd_datei: str, s: float):
        fd = os.open(CONF / fd_datei, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        t = threading.Timer(s, os.close, (fd,))
        t.start()
        self.addCleanup(t.join)

    def test_belegte_sperre_haelt_das_panel_nicht_an(self):
        self.kurz()
        for name, fn in (("Image", am.pairing_revoke), ("allein", srv.pairing_revoke)):
            with self.subTest(panel=name):
                did, token = jc.add_device("Handy", "android", "192.168.1.50")
                self.loslassen_nach("devices.json.lock", 1.2)   # alter Stand: die Schleife steht so lange
                (r,), pause = self.mit_takt(fn(Anfrage({"id": did})))
                self.assertLess(pause, 0.3, "Anmeldung und Healthcheck laufen weiter")
                status = r.status_code
                self.assertEqual(status, 503)
                if name == "Image":                             # kein Gerät darf danach noch hinein
                    self.assertEqual(json.loads(r.body)["code"], "device_store_unavailable")
                    with self.assertRaises(jc.nuorb_devices.StoreError):
                        jc.device_auth(token)
                    for f in CONF.iterdir():
                        f.unlink()

    def test_panel_nennt_den_ganzen_freigabebefehl(self):
        # Review C2: nuorb_devices.py allein läuft auf dem Server nicht
        nd = jc.nuorb_devices
        ganz = ("docker exec -u nuorb nuorb /opt/nuorb/venv/bin/python -I /opt/nuorb/app/nuorb_devices.py unlock --confirm")
        self.assertEqual(nd.UNLOCK_COMMAND, ganz)
        did, _ = jc.add_device("Handy", "android", "192.168.1.50")
        with mock.patch.object(nd, "_write", side_effect=OSError(28, "ENOSPC")):
            ruf(am.pairing_revoke, Anfrage({"id": did}))
        for sprache, hinweis in (("de", "Containername bei Bedarf anpassen"), ("en", "adjust the container name if needed")):
            with self.subTest(sprache), mock.patch.object(jc, "ui_lang", return_value=sprache):
                text = ruf(am.pairing_devices, Anfrage())[1]["detail"]
                self.assertIn(ganz, text)
                self.assertIn(hinweis, text)
                self.assertNotRegex(text, "[\u2013\u2014]")

    def test_volle_platte_sperrt_und_sagt_es(self):
        did, token = jc.add_device("Handy", "android", "192.168.1.50")
        nd = jc.nuorb_devices
        with mock.patch.object(nd, "_write", side_effect=OSError(28, "ENOSPC")):
            st, d = ruf(am.pairing_revoke, Anfrage({"id": did}))
        self.assertEqual((st, d["code"]), (503, "device_store_unavailable"))
        self.assertRegex(d["detail"], "unlock --confirm")
        self.assertRegex(ruf(am.pairing_devices, Anfrage())[1]["detail"], "unlock --confirm")
        with self.assertRaises(HTTPException) as c:             # auch das Panel ohne Image hält sich daran
            srv.devices_read()
        self.assertEqual(c.exception.status_code, 503)
        with self.assertRaises(nd.StoreError):
            jc.device_auth(token)
        audit = (srv.DATA / "audit.log").read_text()
        self.assertIn(f"Device unpairing FAILED: {did}, all devices locked: True", audit)

    def test_auch_das_sperren_scheitert(self):
        did, _ = jc.add_device("Handy", "android", "192.168.1.50")
        nd = jc.nuorb_devices
        with mock.patch.object(nd, "_write", side_effect=OSError(28, "ENOSPC")), \
                mock.patch.object(nd.os, "fchmod", side_effect=OSError(30, "EROFS")):
            st, d = ruf(am.pairing_revoke, Anfrage({"id": did}))
        self.assertEqual(st, 503)
        self.assertIn(nd.STOP_COMMAND, d["detail"])
        self.assertRegex(d["detail"], "NICHT WIDERRUFEN|NOT REVOKED")
        self.assertTrue((APP.parent / "rootfs/etc/s6-overlay/s6-rc.d" / nd.STOP_COMMAND.rsplit("/", 1)[1] / "run").is_file())

    def test_viele_wartende_belegen_den_gemeinsamen_vorrat_nicht(self):
        self.kurz()
        jc.add_device("Handy", "android", "192.168.1.50")
        self.fremde_sperre("pairing.json.lock")

        async def anderes():
            await asyncio.sleep(0.05)
            t0 = time.monotonic()
            await asyncio.to_thread(lambda: None)
            return time.monotonic() - t0
        for fn in (am.pairing_new, srv.pairing_new):
            with self.subTest(fn=fn.__module__):
                r, pause = self.mit_takt(anderes(), *[fn(Anfrage()) for _ in range(40)], frist=15)
                self.assertLess(r[0], 0.3)
                self.assertLess(pause, 0.3)
                self.assertEqual({x.status_code for x in r[1:]}, {503})

    def test_ohne_image_unabhaengig_vom_gehirn_wechsel(self):
        """B8: Ein Gehirn-Wechsel in einem anderen Thread hält BRAIN_LOCK, gebunden an eine andere Ereignisschleife."""
        did, token = jc.add_device("Handy", "android", "192.168.1.50")
        bereit, fertig = threading.Event(), threading.Event()

        async def wechsel():
            async with srv.BRAIN_LOCK:
                bereit.set()
                while not fertig.is_set():
                    await asyncio.sleep(0.02)
        with mock.patch.object(srv, "BRAIN_LOCK", asyncio.Lock()), \
                mock.patch.object(srv, "pair_payload", lambda r, c: {"code": c}):
            t = threading.Thread(target=lambda: asyncio.run(wechsel()))
            t.start()
            try:
                self.assertTrue(bereit.wait(5))
                (w, c), _ = self.mit_takt(srv.pairing_revoke(Anfrage({"id": did})), srv.pairing_new(Anfrage()))
            finally:
                fertig.set()
                t.join()
        self.assertEqual(w, {"ok": True})
        self.assertEqual(len(c["code"]), 9)
        self.assertEqual(jc.device_auth(token).state, "revoked")

    def test_ohne_image_gleich_streng(self):
        """B9: dieselben Regeln wie in der Oberfläche."""
        gut = {"d_0123456789ab": {"name": "x", "token": "a" * 64}}
        roh = json.dumps(gut)
        faelle = {"doppelt": ('{"_revoked": {"' + "b" * 64 + '": {}}, "_revoked": {}}', 0o600), "schreibbar": (roh, 0o666),
                  "ohne token": ('{"d_1": {"name": "x"}}', 0o600), "widerrufe": ('{"_revoked": {"kurz": {}}}', 0o600)}
        for name, (text, modus) in faelle.items():
            with self.subTest(name):
                jc.DEVICES.write_text(text)
                jc.DEVICES.chmod(modus)
                with self.assertRaises(HTTPException) as c:
                    srv.devices_read()
                self.assertEqual(c.exception.status_code, 503)
        jc.DEVICES.write_text(roh)
        jc.DEVICES.chmod(0o600)
        self.assertEqual(srv.devices_read(), gut)

    def test_unbekanntes_geraet_vor_der_ersten_kopplung(self):
        for fn in (am.pairing_revoke, srv.pairing_revoke):
            with self.assertRaises(HTTPException) as c:
                asyncio.run(fn(Anfrage({"id": "d_000000000000"})))
            self.assertEqual(c.exception.status_code, 404)
        self.assertEqual(list(CONF.iterdir()), [], "keine Spur: es bleibt die Ersteinrichtung")
        self.assertEqual(ruf(am.pairing_devices, Anfrage())[1]["devices"], [])
        self.assertNotIn("error", srv.phones_summary())


if __name__ == "__main__":
    unittest.main()
