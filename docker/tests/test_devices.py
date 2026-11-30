"""Geräteliste (docker/app/nuorb_devices.py über nuorb_common.py): Lesefehler, Ersteinrichtung, Widerruf, Rotation.
Läuft auch als root (Rechte-Tests ohne Bezug auf die eigene uid)."""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import fcntl
import gc
import io
import json
import os
import secrets
import stat
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from _lade import APP, lade, temp_ordner

T = temp_ordner("devices")
jc = lade("nuorb_common_devices_test", APP / "nuorb_common.py", {"HERMES_HOME": str(T / "h"), "NUORB_MODELS": str(T / "models")})
nd = jc.nuorb_devices


def geheim() -> str:
    return secrets.token_urlsafe(32)


def rid() -> str:
    return "rot_" + secrets.token_hex(16)


class Basis(unittest.TestCase):
    def setUp(self):
        d = T / self.id().rsplit(".", 1)[-1]
        d.mkdir()
        self.p = d / "devices.json"
        patch = mock.patch.object(jc, "DEVICES", self.p)
        patch.start()
        self.addCleanup(patch.stop)

    def lock(self) -> Path:
        return self.p.with_name("devices.json.lock")

    def daten(self) -> dict:
        return json.loads(self.p.read_text(encoding="utf-8"))


class Widerrufsfehler(Basis):
    """Bündel B4: Frist für die Sperre, und nach einem gescheiterten Widerruf hat kein Gerät mehr Zugriff. Volle Platte
    und hängende Zugriffe sind ersetzt."""

    def setUp(self):
        super().setUp()
        for name, wert in (("LOCK_TIMEOUT", 0.3), ("REVOKE_TIMEOUT", 1.0), ("CLOSE_TIMEOUT", 0.5)):
            p = mock.patch.object(nd, name, wert, create=True)
            p.start()
            self.addCleanup(p.stop)
        self.did, self.token = jc.add_device("Handy", "android", "192.168.1.50")

    def halten(self):
        fd = os.open(self.lock(), os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)

    def mit_frist(self, fn, *a):
        """Ergebnis oder Ausnahme, „hängt“ nach 3 s."""
        out: list = ["hängt"]

        def lauf():
            try:
                out[0] = fn(*a)
            except Exception as exc:   # noqa: BLE001
                out[0] = exc
        t = threading.Thread(target=lauf, daemon=True)
        t.start()
        t.join(3)
        return out[0]

    def zugang(self) -> str:
        try:
            return nd.check(self.p, self.token).state
        except nd.StoreError as exc:
            return exc.reason

    def test_jede_aenderung_hat_eine_frist(self):
        self.halten()
        faelle = {"touch": (nd.touch, self.p, self.token, "192.168.1.50"), "coding": (nd.set_coding, self.p, self.did, True),
                  "start": (nd.rotation_start, self.p, self.token, rid(), geheim(), nd.sha(geheim())),
                  "add": (nd.add, self.p, {"name": "x"})}
        for name, (fn, *a) in faelle.items():
            with self.subTest(name):
                exc = self.mit_frist(fn, *a)
                self.assertIsInstance(exc, nd.StoreError)
                self.assertEqual(exc.reason, "busy")
        self.assertEqual(self.zugang(), "ok", "nur ein Widerruf sperrt")

    def test_volle_platte(self):
        with mock.patch.object(nd, "_write", side_effect=OSError(28, "ENOSPC")):
            exc = self.mit_frist(nd.revoke, self.p, self.did)
        self.assertIsInstance(exc, Exception)
        self.assertEqual(self.zugang(), "locked")
        self.assertTrue(exc.closed)
        self.assertIn(self.did, self.daten())

    def test_belegte_sperre(self):
        self.halten()
        exc = self.mit_frist(nd.revoke, self.p, self.did)
        self.assertNotEqual(exc, "hängt")
        self.assertEqual((self.zugang(), exc.closed, exc.why), ("locked", True, "busy"))

    def test_haengender_schreiber_oeffnet_spaeter_nichts(self):
        weiter, echt = threading.Event(), nd._write

        def langsam(p, data):
            weiter.wait(10)
            return echt(p, data)
        alt = self.p.read_bytes()
        with mock.patch.object(nd, "_write", langsam):
            exc = self.mit_frist(nd.revoke, self.p, self.did)
            self.assertEqual((exc.why, self.zugang()), ("TimeoutError", "locked"))
            weiter.set()
            time.sleep(0.2)
        self.p.write_bytes(alt)                                    # alter Stand kommt zurück: bleibt gesperrt
        self.assertEqual(self.zugang(), "locked")

    def test_gesperrt_bleibt_gesperrt_bis_alle_widerrufen_sind(self):
        _, zweites = jc.add_device("Tablet", "android", "172.16.0.51")
        self.assertTrue(nd.lock_all(self.p))
        for fn in (lambda: jc.add_device("Neu", "web", "172.16.0.52"), lambda: nd.set_coding(self.p, self.did, True),
                   lambda: nd.touch(self.p, self.token, ""), lambda: nd.prune(self.p, 365), jc.devices):
            with self.assertRaises(nd.StoreError):
                fn()
        with self.assertRaises(ValueError):                        # gesperrt ist nicht kaputt
            nd.reset_broken(self.p)
        self.assertTrue(nd.revoke(self.p, self.did))               # geht weiter, öffnet aber nichts
        self.assertEqual(self.zugang(), "locked")
        with mock.patch.object(nd, "_write", side_effect=OSError(28, "ENOSPC")), self.assertRaises(OSError):
            nd.unlock_all(self.p)
        self.assertEqual(self.zugang(), "locked")
        self.assertEqual(nd.unlock_all(self.p), 1)
        self.assertEqual((self.zugang(), nd.check(self.p, zweites).state), ("revoked", "revoked"))
        self.assertEqual(stat.S_IMODE(self.lock().stat().st_mode), 0o600)
        _, neu = jc.add_device("Neu", "web", "172.16.0.52")
        self.assertEqual(nd.check(self.p, neu).state, "ok")

    def spur(self) -> dict:
        """Alles im Ordner: Namen, Inhalt, Modus und Zeit (nanosekundengenau)."""
        return {f.name: (f.read_bytes(), f.stat().st_mode, f.stat().st_mtime_ns) for f in sorted(self.p.parent.iterdir())}

    def test_freigabe_nur_bei_gesetzter_sperre(self):
        # Review C2, Ablauf 1: Ersteinrichtung. Weder Datei noch Sperrdatei, es darf auch keine entstehen
        self.p.unlink()
        self.lock().unlink()
        leer = self.spur()
        for _ in range(2):
            with self.assertRaises(nd.StoreError) as c:
                nd.unlock_all(self.p)
            self.assertEqual(c.exception.reason, "not_locked")
            self.assertEqual(self.spur(), leer)
            self.assertFalse(self.lock().exists())
        self.assertIsNone(nd.load(self.p), "danach ist es weiter die Ersteinrichtung, kein „verloren“")
        # Ablauf 2: gesunde, offene Liste mit zwei Geräten: kein Gerät wird widerrufen, kein Byte ändert sich
        jc.add_device("Handy", "android", "192.168.1.50")
        _, zweites = jc.add_device("Tablet", "android", "172.16.0.51")
        vorher = self.spur()
        with self.assertRaises(nd.StoreError) as c:
            nd.unlock_all(self.p)
        self.assertEqual(c.exception.reason, "not_locked")
        self.assertEqual(self.spur(), vorher)
        self.assertEqual(nd.check(self.p, zweites).state, "ok")
        # v0.7.7: Liste ohne Sperrdatei
        self.lock().unlink()
        vorher = self.spur()
        with self.assertRaises(nd.StoreError):
            nd.unlock_all(self.p)
        self.assertEqual(self.spur(), vorher)

    def test_freigabe_prueft_unter_der_sperre_noch_einmal(self):
        # wird die Sperre zwischen erster Prüfung und flock aufgehoben (zweiter Aufruf), ändert sich nichts mehr
        did, token = jc.add_device("Handy", "android", "192.168.1.50")
        self.assertTrue(nd.lock_all(self.p))
        echt = nd._flock

        @contextlib.contextmanager
        def dazwischen(lock, **kw):
            with echt(lock, **kw):
                self.lock().chmod(0o600)
                yield
        with mock.patch.object(nd, "_flock", dazwischen):
            vorher = self.spur()
            with self.assertRaises(nd.StoreError) as c:
                nd.unlock_all(self.p)
        self.assertEqual(c.exception.reason, "not_locked")
        self.assertEqual({k: v[0] for k, v in self.spur().items()}, {k: v[0] for k, v in vorher.items()})
        self.assertEqual(nd.check(self.p, token).state, "ok")

    def test_notfallwerkzeug_ohne_sperre_meldet_fehler(self):
        self.p.unlink()
        self.lock().unlink()
        leer, err = self.spur(), io.StringIO()
        with mock.patch.object(nd, "default_path", return_value=self.p), contextlib.redirect_stderr(err):
            self.assertEqual(nd.main(["unlock", "--confirm"]), 1)
        self.assertIn("not locked", err.getvalue())
        self.assertEqual(self.spur(), leer)
        self.assertFalse(self.lock().exists())

    # Review C4: ein angenommener Widerruf läuft nach dem Abbruch der Anfrage zu Ende
    def abgebrochen(self, fn, *args):
        """Pool mit einem Thread belegen, fn dahinter in die Schlange stellen, den wartenden Task abbrechen, den Pool
        freigeben und warten, bis er leer ist. Gibt die Meldungen der Ereignisschleife zurück (nicht abgeholte Fehler)."""
        meldungen: list = []

        async def szenario():
            asyncio.get_running_loop().set_exception_handler(lambda _l, c: meldungen.append(c))
            frei, pool = threading.Event(), concurrent.futures.ThreadPoolExecutor(1, "test-revoke")
            pool.submit(frei.wait, 10)
            with mock.patch.object(nd, "REVOKE_POOL", pool):
                task = asyncio.ensure_future(nd.revoke_in_thread(fn, *args))
                await asyncio.sleep(0.1)                      # steht jetzt wartend in der Schlange
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            frei.set()
            await asyncio.get_running_loop().run_in_executor(None, pool.shutdown)   # wartet auf die Schlange
            del task
            gc.collect()
            await asyncio.sleep(0.1)
        asyncio.run(szenario())
        return meldungen

    def test_wartender_widerruf_laeuft_nach_abbruch_zu_ende(self):
        self.assertEqual(self.abgebrochen(nd.revoke, self.p, self.did), [])
        self.assertEqual(nd.check(self.p, self.token).state, "revoked")
        self.assertNotIn(self.did, nd.devices(self.p))

    def test_fehler_ohne_wartenden_wird_abgeholt(self):
        def kaputt():
            raise ValueError("kein Platz")
        self.assertEqual(self.abgebrochen(kaputt), [])

    def test_gescheiterter_wartender_widerruf_sperrt_wie_sonst(self):
        # Fristen und Sperren bleiben, wie sie waren: scheitert der Widerruf nach dem Abbruch, sind alle Geräte gesperrt
        with mock.patch.object(nd, "_write", side_effect=OSError(28, "ENOSPC")):
            self.assertEqual(self.abgebrochen(nd.revoke, self.p, self.did), [])
        self.assertEqual(self.zugang(), "locked")

    def test_widerruf_ohne_abbruch_wie_vorher(self):
        async def lauf():
            return await nd.revoke_in_thread(nd.revoke, self.p, self.did)
        self.assertTrue(asyncio.run(lauf()))

        async def fehler():
            return await nd.revoke_in_thread(lambda: 1 / 0)
        with self.assertRaises(ZeroDivisionError):
            asyncio.run(fehler())

    def test_kaputt_und_gesperrt(self):
        self.assertTrue(nd.lock_all(self.p))
        self.p.write_bytes(b"{")
        with self.assertRaises(nd.StoreError):
            nd.unlock_all(self.p)
        nd.reset_broken(self.p)
        self.assertEqual(self.zugang(), "locked", "das Zurücksetzen hebt die Sperre nicht auf")
        self.assertEqual(nd.unlock_all(self.p), 0)
        self.assertEqual(self.zugang(), "unknown")

    def test_ersteinrichtung_bleibt_ersteinrichtung(self):
        self.p.unlink()
        self.lock().unlink()
        self.assertFalse(nd.lock_all(self.p), "keine Liste: nichts zu sperren, keine Spur")
        self.assertFalse(self.lock().exists())
        self.assertIsNone(nd.load(self.p))

    def test_sperren_scheitert(self):
        for name in ("fchmod", "fsync"):
            with self.subTest(name), mock.patch.object(nd, "_write", side_effect=OSError(28, "ENOSPC")), \
                    mock.patch.object(nd.os, name, side_effect=OSError(30, "EROFS")):
                with self.assertRaises(nd.RevokeFailed) as c:
                    nd.revoke(self.p, self.did)
                self.assertFalse(c.exception.closed)
                self.assertIn(nd.STOP_COMMAND, str(c.exception))

    def test_liste_aus_v077_ohne_handarbeit(self):
        """v0.7.7 legt Liste und Sperrdatei mit 0600 an. Es kommt keine neue Datei dazu."""
        self.p.write_text(json.dumps({"d_0123456789ab": {"name": "x", "platform": "android", "token": nd.sha(self.token),
                                                         "created": "", "last_seen": "", "ip": ""}}))
        for f in (self.p, self.lock()):
            f.chmod(0o600)
        vorher = sorted(x.name for x in self.p.parent.iterdir())
        self.assertEqual(nd.touch(self.p, self.token, "192.168.1.50").state, "ok")
        self.assertEqual(sorted(x.name for x in self.p.parent.iterdir()), vorher)
        self.assertTrue(nd.revoke(self.p, "d_0123456789ab"))
        self.assertEqual(self.zugang(), "revoked")


class Lesefehler(Basis):
    def alle_lehnen_ab(self, grund: str, token: str):
        vorher = {f.name: f.lstat() for f in self.p.parent.iterdir()}
        for name, f in {"devices": jc.devices, "auth": lambda: jc.device_auth(token), "ohne Token": lambda: jc.device_auth(""),
                        "zu lang": lambda: jc.device_auth("x" * 500), "token": lambda: jc.device_for_token(token),
                        "add": lambda: jc.add_device("Neu", "android", "192.168.1.50"),
                        "revoke": lambda: jc.revoke_device("d_000000000000"),
                        "coding": lambda: jc.set_device_coding("d_000000000000", True),
                        "platz": lambda: nd.check_room(self.p),
                        "start": lambda: nd.rotation_start(self.p, token, rid(), geheim(), nd.sha(geheim())),
                        "confirm": lambda: nd.rotation_confirm(self.p, token, rid())}.items():
            with self.subTest(aufruf=name), self.assertRaises(nd.StoreError) as c:
                f()
            self.assertEqual(c.exception.reason, grund)
        nachher = {f.name: f.lstat() for f in self.p.parent.iterdir()}
        self.assertEqual({k: (v.st_ino, v.st_size) for k, v in vorher.items()},
                         {k: (v.st_ino, v.st_size) for k, v in nachher.items()}, "nichts angelegt, nichts überschrieben")

    def kaputt(self, inhalt: bytes, grund: str = "invalid"):
        _, token = jc.add_device("Handy", "android", "192.168.1.50")
        self.p.write_bytes(inhalt)
        self.alle_lehnen_ab(grund, token)
        self.assertEqual(self.p.read_bytes(), inhalt)

    def test_fehlt_nach_einer_kopplung(self):
        _, token = jc.add_device("Handy", "android", "192.168.1.50")
        self.p.unlink()
        self.alle_lehnen_ab("missing", token)

    def test_leer(self):
        self.kaputt(b"")

    def test_abgeschnitten(self):
        self.kaputt(b'{"d_1": {"token": "a')

    def test_kein_utf8(self):
        self.kaputt(b'{"d_1": {"token": "\xff"}}')

    def test_tief_verschachtelt(self):
        self.kaputt(b"[" * 200000)

    def test_zu_gross(self):
        self.kaputt(b"{" + b" " * nd.MAX_BYTES + b"}", "too_large")

    def test_falsche_form(self):
        h = "a" * 64
        rot = {"request_id": rid(), "next": h, "proof": h, "started": 1, "until": 2}
        for i, inhalt in enumerate((
                [], None, {"d_1": []}, {"d_1": {}}, {"d_1": {"token": 5}}, {"_revoked": []}, {"_revoked": {"kurz": {}}},
                {"_revoked": {h: 1}}, {"d_1": {"token": h, "rotation": {}}}, {"d_1": {"token": h, "rotation": {**rot, "until": "x"}}},
                {"d_1": {"token": h, "rotation": {**rot, "started": 10**30}}}, {"d_1": {"token": h, "rotation": None}},
                {"d_1": {"token": h, "proof": None}}, {"d_1": {"token": h, "proof": ""}}, {"d_1": {"token": h, "rotated": 1}},
                {"d_1": {"token": h, "rotation_starts": ["x"]}})):
            with self.subTest(i=i, inhalt=inhalt):
                self.p.write_text(json.dumps(inhalt))
                with self.assertRaises(nd.StoreError):
                    jc.device_auth("irgendwas")

    def test_doppelte_schluessel(self):
        """Der zweite Eintrag würde den ersten still ersetzen, z. B. eine leere Widerrufsliste die echte."""
        self.kaputt(('{"_revoked": {"%s": {}}, "_revoked": {}}' % ("a" * 64)).encode())

    def test_symlink(self):
        _, token = jc.add_device("Handy", "android", "192.168.1.50")
        ziel = self.p.with_name("ziel.json")
        self.p.rename(ziel)
        self.p.symlink_to(ziel)
        self.alle_lehnen_ab("unsafe", token)

    def test_hardlink(self):
        _, token = jc.add_device("Handy", "android", "192.168.1.50")
        os.link(self.p, self.p.with_name("zweiter.json"))
        self.alle_lehnen_ab("unsafe", token)

    def test_fuer_andere_schreibbar(self):
        _, token = jc.add_device("Handy", "android", "192.168.1.50")
        self.p.chmod(0o660)
        self.alle_lehnen_ab("unsafe", token)

    def test_ordner_und_fifo(self):
        _, token = jc.add_device("Handy", "android", "192.168.1.50")
        self.p.unlink()
        self.p.mkdir()
        self.alle_lehnen_ab("unsafe", token)
        self.p.rmdir()
        os.mkfifo(self.p)
        self.alle_lehnen_ab("unsafe", token)

    def test_lesefehler_des_systems(self):
        """Wie fehlende Rechte (als root nicht nachstellbar) oder ein Fehler des Datenträgers."""
        _, token = jc.add_device("Handy", "android", "192.168.1.50")
        echt = os.open

        def kaputt(path, *a, **k):
            if Path(path) == self.p:
                raise PermissionError(13, "Permission denied")
            return echt(path, *a, **k)
        with mock.patch.object(nd.os, "open", kaputt):
            self.alle_lehnen_ab("unreadable", token)

    def test_sperrdatei_als_symlink(self):
        did, _ = jc.add_device("Handy", "android", "192.168.1.50")
        self.lock().unlink()
        self.lock().symlink_to(self.p.with_name("anderswo"))
        with self.assertRaises(nd.StoreError):
            jc.revoke_device(did)
        self.assertFalse(self.p.with_name("anderswo").exists())


class Ersteinrichtung(Basis):
    def test_ohne_datei_und_ohne_spur(self):
        self.assertEqual(jc.devices(), {})
        self.assertEqual(jc.device_auth("x").state, "unknown")
        self.assertEqual(jc.device_auth("").state, "none")
        self.assertFalse(jc.revoke_device("d_000000000000"))
        self.assertFalse(jc.set_device_coding("d_000000000000", True))
        with self.assertRaises(nd.RotationError):
            nd.rotation_start(self.p, geheim(), rid(), geheim(), nd.sha(geheim()))
        self.assertEqual(list(self.p.parent.iterdir()), [], "nur lesen hinterlässt keine Spur")
        did, token = jc.add_device("Handy", "android", "192.168.1.50")
        self.assertEqual(jc.device_auth(token), nd.Auth("ok", did))
        self.assertTrue(self.lock().exists())
        self.assertEqual(stat.S_IMODE(self.p.stat().st_mode), 0o600)

    def test_volle_platte_beim_ersten_mal_bleibt_ersteinrichtung(self):
        with mock.patch.object(nd.os, "replace", side_effect=OSError(28, "No space left on device")), self.assertRaises(OSError):
            jc.add_device("Handy", "android", "192.168.1.50")
        self.assertFalse(self.lock().exists())
        self.assertEqual(jc.devices(), {})
        jc.add_device("Handy", "android", "192.168.1.50")
        self.assertEqual(len(jc.devices()), 1)

    def test_alle_geraete_entfernt_ist_keine_ersteinrichtung(self):
        did, _ = jc.add_device("Handy", "android", "192.168.1.50")
        jc.revoke_device(did)
        self.assertEqual(jc.devices(), {})
        self.p.unlink()
        with self.assertRaises(nd.StoreError):
            jc.devices()

    def test_erste_kopplung_gleichzeitig_mit_lesern(self):
        fehler: list = []
        stop = threading.Event()

        def lesen():
            while not stop.is_set():
                try:
                    jc.device_auth("x")
                except Exception as exc:
                    fehler.append(exc)
                    return
        leser = [threading.Thread(target=lesen) for _ in range(3)]
        for t in leser:
            t.start()
        schreiber = [threading.Thread(target=jc.add_device, args=(f"G{i}", "web", "192.168.1.50")) for i in range(8)]
        for t in schreiber:
            t.start()
        for t in schreiber:
            t.join()
        stop.set()
        for t in leser:
            t.join()
        self.assertEqual(fehler, [])
        self.assertEqual(len(jc.devices()), 8)


class Bestand(Basis):
    """Datei, wie sie v0.7.7 schreibt (mit und ohne Sperrdatei daneben): weiter ohne neues Koppeln."""

    def test_heutige_datei(self):
        token = geheim()
        alt = {"d_0123456789ab": {"name": "Händy", "platform": "android", "token": nd.sha(token), "created": "2026-11-01T10:00:00+01:00",
                                  "last_seen": "2026-11-29T10:00:00+01:00", "ip": "192.168.1.50", "coding": True}}
        for mit_sperre in (False, True):
            with self.subTest(sperre=mit_sperre):
                self.p.write_text(json.dumps(alt, indent=1, ensure_ascii=False), encoding="utf-8")
                self.p.chmod(0o600)
                if mit_sperre:
                    self.lock().touch(0o600)
                jc._seen_cache.clear()
                self.assertEqual(jc.device_auth(token, "192.168.1.50"), nd.Auth("ok", "d_0123456789ab"))
                self.assertEqual({k: v for k, v in jc.devices()["d_0123456789ab"].items() if k != "last_seen"},
                                 {k: v for k, v in alt["d_0123456789ab"].items() if k != "last_seen"})
                self.p.unlink()
                self.lock().unlink(missing_ok=True)

    def test_unbekannte_zusatzfelder_bleiben(self):
        did, _ = jc.add_device("Handy", "android", "192.168.1.50")
        d = self.daten()
        d["_spaeter"], d[did]["neu"] = {"x": 1}, 5
        self.p.write_text(json.dumps(d))
        jc.set_device_coding(did, True)
        self.assertEqual((self.daten()["_spaeter"], self.daten()[did]["neu"]), ({"x": 1}, 5))
        self.assertEqual(list(jc.devices()), [did])
        self.assertFalse(jc.revoke_device("_spaeter"))
        self.assertFalse(jc.set_device_coding("_spaeter", True))


class Widerruf(Basis):
    def test_nur_hash_id_und_zeit(self):
        did, token = jc.add_device("Privat", "android", "192.168.1.50")
        self.assertTrue(jc.revoke_device(did))
        self.assertFalse(jc.revoke_device(did))
        d = self.daten()
        self.assertEqual(list(d), ["_revoked"])
        self.assertEqual(list(d["_revoked"]), [nd.sha(token)])
        self.assertEqual(set(d["_revoked"][nd.sha(token)]), {"id", "at"})
        self.assertNotIn("Privat", self.p.read_text())
        self.assertEqual(jc.device_auth(token), nd.Auth("revoked"))
        self.assertEqual(jc.device_auth(geheim()), nd.Auth("unknown"))
        self.assertIsNone(jc.device_for_token(token))

    def test_gewinnt_auch_wenn_das_geraet_wieder_in_der_liste_steht(self):
        did, token = jc.add_device("Handy", "android", "192.168.1.50")
        alt = self.daten()[did]
        jc.revoke_device(did)
        d = self.daten()
        d[did] = alt
        self.p.write_text(json.dumps(d))
        self.assertEqual(jc.device_auth(token).state, "revoked")
        with self.assertRaises(nd.RotationError) as c:
            nd.rotation_start(self.p, token, rid(), geheim(), nd.sha(geheim()))
        self.assertEqual(c.exception.code, "revoked")

    def test_vergleich_ohne_vorzeitiges_ende(self):
        ids = [jc.add_device(f"G{i}", "web", "192.168.1.50") for i in range(6)]
        for did, _ in ids[:3]:
            jc.revoke_device(did)
        zahlen = []
        for token in (ids[0][1], ids[2][1], ids[3][1], ids[5][1], geheim()):
            with mock.patch.object(nd.hmac, "compare_digest", wraps=nd.hmac.compare_digest) as cd:
                nd.check(self.p, token)
            zahlen.append(cd.call_count)
        self.assertEqual(len(set(zahlen)), 1, zahlen)

    def test_platz_fuer_jeden_widerruf_bleibt(self):
        with mock.patch.object(nd, "MAX_SLOTS", 8):
            ids = []
            with self.assertRaises(nd.StoreFull):
                for i in range(9):
                    ids.append(jc.add_device(f"G{i}", "web", "192.168.1.50"))
            self.assertEqual(len(ids), 4)
            with self.assertRaises(nd.StoreFull):
                nd.check_room(self.p)
            for did, token in ids:
                nd.rotation_start(self.p, token, rid(), geheim(), nd.sha(geheim()))
                self.assertTrue(jc.revoke_device(did))
            self.assertEqual(len(self.daten()["_revoked"]), 8, "keiner verdrängt")
            for _, token in ids:
                self.assertEqual(jc.device_auth(token).state, "revoked")
            with self.assertRaises(nd.StoreFull):
                jc.add_device("Neu", "web", "192.168.1.50")

    def test_volle_liste_passt_in_die_datei(self):
        voll = {f"d_{i:012x}": {"name": '"' * 60, "platform": "x" * 20, "token": "a" * 64, "created": jc.now_iso(),
                                "last_seen": jc.now_iso(), "ip": "f" * 60, "coding": True, "proof": "b" * 64,
                                "rotation": {"request_id": "r" * 64, "next": "c" * 64, "proof": "d" * 64, "started": 1 << 35, "until": 1 << 35},
                                "rotated": {"request_id": "r" * 64, "at": jc.now_iso()}, "rotation_starts": [1 << 35] * 5}
                for i in range(nd.MAX_SLOTS // 2)}
        self.assertLess(len(json.dumps(voll, indent=1)) + 120 * len(voll), nd.MAX_BYTES)   # 120: Name mit 4-Byte-Zeichen
        rev = {"_revoked": {f"{i:064x}": {"id": "d_" + "0" * 12, "at": jc.now_iso()} for i in range(nd.MAX_SLOTS)}}
        self.assertLess(len(json.dumps(rev, indent=1)), nd.MAX_BYTES)

    def test_gleichzeitig_mit_zuletzt_gesehen_und_rotation(self):
        for runde in range(10):
            did, alt = jc.add_device(f"Rennen{runde}", "web", "192.168.1.50")
            neu, r = geheim(), rid()
            start = threading.Barrier(4)

            def lauf(f, start=start):
                start.wait()
                for _ in range(5):
                    with contextlib.suppress(nd.RotationError):
                        f()
            aktionen = [lambda alt=alt: nd.touch(self.p, alt, "192.168.1.50"),
                        lambda alt=alt, r=r, neu=neu: nd.rotation_start(self.p, alt, r, neu, nd.sha("n")),
                        lambda r=r, neu=neu: nd.rotation_confirm(self.p, neu, r),
                        lambda did=did: jc.revoke_device(did)]
            faeden = [threading.Thread(target=lauf, args=(f,)) for f in aktionen]
            for t in faeden:
                t.start()
            for t in faeden:
                t.join()
            self.assertNotIn(did, jc.devices())
            self.assertNotIn(jc.device_auth(alt).state, ("ok", "pending", "expired"))
            self.assertNotIn(jc.device_auth(neu).state, ("ok", "pending", "expired"))
            self.assertIn("revoked", (jc.device_auth(alt).state, jc.device_auth(neu).state))


class Rotation(Basis):
    def setUp(self):
        super().setUp()
        self.did, self.alt = jc.add_device("Handy", "android", "192.168.1.50")
        self.neu, self.nachweis, self.rid = geheim(), geheim(), rid()
        self.t = time.time()

    def start(self, token=None, now=None, **kw):
        a = {"request_id": self.rid, "new_token": self.neu, "next_proof": nd.sha(self.nachweis), **kw}
        return nd.rotation_start(self.p, token or self.alt, now=self.t if now is None else now, **a)

    def abgelehnt(self, status, code, f, *a, **k):
        vorher = self.p.read_bytes()
        with self.assertRaises(nd.RotationError) as c:
            f(*a, **k)
        self.assertEqual((c.exception.status, c.exception.code), (status, code))
        self.assertEqual(self.p.read_bytes(), vorher, "nichts geändert")
        return c.exception

    def test_ablauf_mit_verlorenen_antworten(self):
        r1 = self.start()
        self.assertEqual((r1["state"], r1["device_id"], r1["replayed"]), ("pending", self.did, False))
        self.assertIn(r1["expires_in"], (nd.ROTATION_GRACE - 1, nd.ROTATION_GRACE))   # Frist zählt ab der vollen Sekunde
        r2 = self.start(now=self.t + 100)
        self.assertEqual((r2["replayed"], r2["old_token_valid_until"], r2["expires_in"]),
                         (True, r1["old_token_valid_until"], r1["expires_in"] - 100))
        # beide gültig im Rahmen: alt überall, neu nur zum Bestätigen
        self.assertEqual(nd.check(self.p, self.alt, self.t + 100), nd.Auth("ok", self.did))
        self.assertEqual(nd.check(self.p, self.neu, self.t + 100), nd.Auth("pending", self.did))
        self.assertFalse(nd.rotation_confirm(self.p, self.neu, self.rid)["replayed"])
        self.assertTrue(nd.rotation_confirm(self.p, self.neu, self.rid)["replayed"])
        self.assertEqual(nd.check(self.p, self.neu), nd.Auth("ok", self.did))
        self.assertEqual(nd.check(self.p, self.alt), nd.Auth("unknown"), "altes sofort ungültig, aber nie „widerrufen“")
        self.assertTrue(self.start(token=self.neu)["replayed"], "Start nach der Bestätigung wiederholt")
        self.abgelehnt(401, "unknown", self.start)
        text = self.p.read_text()
        for g in (self.alt, self.neu, self.nachweis):
            self.assertNotIn(g, text)

    def test_altes_token_nur_kurz_neues_bleibt_bestaetigbar(self):
        self.start()
        ende = int(self.t) + nd.ROTATION_GRACE
        self.assertEqual(nd.check(self.p, self.alt, ende - 1).state, "ok")
        self.assertEqual(nd.check(self.p, self.alt, ende), nd.Auth("expired", self.did))
        self.assertEqual(nd.check(self.p, self.alt, self.t - 3600).state, "expired", "Uhr zurückgestellt: nicht länger")
        self.abgelehnt(401, "expired", self.start, now=ende)
        self.assertEqual(nd.rotation_confirm(self.p, self.neu, self.rid, now=ende + 30 * 86400)["state"], "active")

    def test_andere_frist_in_der_datei_verlaengert_nicht(self):
        self.start()
        d = self.daten()
        d[self.did]["rotation"]["until"] += 10**6
        self.p.write_text(json.dumps(d))
        self.assertEqual(nd.check(self.p, self.alt, self.t + nd.ROTATION_GRACE + 1).state, "expired")

    def test_andere_anfrage_ersetzt_eine_offene_nicht(self):
        self.start()
        e = self.abgelehnt(409, "rotation_pending", self.start, request_id=rid(), new_token=geheim())
        self.assertGreater(e.extra["retry_after"], 0)
        self.abgelehnt(409, "rotation_conflict", self.start, new_token=geheim())
        self.abgelehnt(409, "rotation_conflict", self.start, next_proof=nd.sha("anders"))
        self.abgelehnt(409, "rotation_conflict", nd.rotation_confirm, self.p, self.neu, rid())
        self.abgelehnt(409, "rotation_conflict", nd.rotation_confirm, self.p, self.alt, self.rid)
        self.abgelehnt(401, "unknown", nd.rotation_confirm, self.p, geheim(), self.rid)
        self.abgelehnt(401, "pending", self.start, token=self.neu)

    def test_feste_regeln(self):
        schwach = ["", "kurz", "A" * 43, self.neu + "A", self.neu[:-1] + "B", self.neu[:-1] + "\n", None, 5, "ä" * 43]
        for s in schwach:
            with self.subTest(token=s):
                self.abgelehnt(400, "rotation_invalid", self.start, new_token=s)
        for r in ("", "kurz", "x" * 65, "x" * 30 + "\n", None, []):
            with self.subTest(request_id=r):
                self.abgelehnt(400, "rotation_invalid", self.start, request_id=r)
                self.abgelehnt(400, "rotation_invalid", nd.rotation_confirm, self.p, self.neu, r)
        for n in ("", "g" * 64, None, "A" * 64):
            self.abgelehnt(400, "rotation_invalid", self.start, next_proof=n)
        self.abgelehnt(409, "rotation_conflict", self.start, next_proof=nd.sha(self.neu))
        self.assertTrue(all(nd.strong_secret(secrets.token_urlsafe(32)) for _ in range(2000)))

    def test_bekanntes_token_wird_nie_neues(self):
        weg, t_weg = jc.add_device("Weg", "web", "192.168.1.50")
        jc.revoke_device(weg)
        andere = jc.add_device("Zweites", "web", "192.168.1.50")[1]
        for t in (self.alt, andere, t_weg):
            self.abgelehnt(409, "rotation_conflict", self.start, new_token=t)

    def test_nachweis_schuetzt_ab_der_ersten_rotation(self):
        self.start()
        nd.rotation_confirm(self.p, self.neu, self.rid)
        dieb = {"request_id": rid(), "new_token": geheim(), "next_proof": nd.sha(geheim())}
        self.abgelehnt(403, "rotation_proof_required", self.start, token=self.neu, **dieb)
        self.abgelehnt(403, "rotation_proof_required", self.start, token=self.neu, **dieb, proof=geheim())
        self.abgelehnt(409, "rotation_conflict", self.start, token=self.neu, **{**dieb, "next_proof": nd.sha(self.nachweis)},
                       proof=self.nachweis)
        self.assertEqual(self.start(token=self.neu, **dieb, proof=self.nachweis)["state"], "pending")
        self.abgelehnt(403, "rotation_proof_required", self.start, token=self.neu, **dieb)   # auch die Wiederholung

    def test_nachweis_ab_der_kopplung(self):
        did, token = jc.add_device("Neu", "android", "192.168.1.50", nd.sha(self.nachweis))
        self.abgelehnt(403, "rotation_proof_required", self.start, token=token, next_proof=nd.sha(geheim()))
        self.assertEqual(self.start(token=token, next_proof=nd.sha(geheim()), proof=self.nachweis)["device_id"], did)

    def test_hoechstens_fuenf_am_tag_wiederholungen_zaehlen_nicht(self):
        token, nachweis = self.alt, None
        for _ in range(nd.ROTATION_PER_DAY):
            neu, n, r = geheim(), geheim(), rid()
            for _ in range(3):
                self.start(token=token, request_id=r, new_token=neu, next_proof=nd.sha(n), proof=nachweis)
            nd.rotation_confirm(self.p, neu, r)
            token, nachweis = neu, n
        kw = {"token": token, "request_id": rid(), "new_token": geheim(), "next_proof": nd.sha(geheim()), "proof": nachweis}
        self.assertGreater(self.abgelehnt(429, "rotation_limit", self.start, **kw).extra["retry_after"], 86000)
        self.assertEqual(self.start(**kw, now=self.t + 86401)["state"], "pending")

    def test_widerruf_sperrt_beide(self):
        self.start()
        jc.revoke_device(self.did)
        for t in (self.alt, self.neu):
            self.assertEqual(jc.device_auth(t).state, "revoked")
        self.abgelehnt(401, "revoked", nd.rotation_confirm, self.p, self.neu, self.rid)
        self.abgelehnt(401, "revoked", self.start)

    def test_panel_sieht_nur_zeiten(self):
        self.start()
        v = nd.rotation_view(jc.devices()[self.did])
        self.assertIsNone(v["rotated_at"])
        self.assertTrue(v["rotation_started"])
        nd.rotation_confirm(self.p, self.neu, self.rid)
        v = nd.rotation_view(jc.devices()[self.did])
        self.assertTrue(v["rotated_at"])
        self.assertIsNone(v["rotation_started"])
        self.assertEqual(set(v), {"rotated_at", "rotation_started"})


class Werkzeug(Basis):
    def lauf(self, *argv) -> tuple[int, str]:
        aus = io.StringIO()
        with mock.patch.object(nd, "default_path", lambda: self.p), contextlib.redirect_stdout(aus), contextlib.redirect_stderr(aus):
            return nd.main(list(argv)), aus.getvalue()

    def test_reset_nur_bei_kaputter_liste_und_mit_bestaetigung(self):
        self.assertEqual(self.lauf("reset", "--confirm")[0], 2)
        self.assertEqual(list(self.p.parent.iterdir()), [], "Ersteinrichtung bleibt Ersteinrichtung")
        _, token = jc.add_device("Handy", "android", "192.168.1.50")
        self.assertEqual(self.lauf("reset", "--confirm")[0], 2)
        self.assertEqual(jc.device_auth(token).state, "ok")
        self.p.write_bytes(b"kaputt")
        self.assertEqual(self.lauf("status")[0], 1)
        self.assertEqual(self.lauf("reset")[0], 2)
        self.assertEqual(self.p.read_bytes(), b"kaputt")
        self.assertEqual(self.lauf("reset", "--confirm")[0], 0)
        self.assertEqual([f.read_bytes() for f in self.p.parent.glob("devices.json.broken-*")], [b"kaputt"])
        self.assertEqual(jc.device_auth(token).state, "unknown")
        self.assertEqual(self.lauf("status")[0], 0)

    def test_reset_folgt_keinem_symlink(self):
        jc.add_device("Handy", "android", "192.168.1.50")
        ziel = self.p.with_name("ziel")
        self.p.rename(ziel)
        inhalt = ziel.read_bytes()
        self.p.symlink_to(ziel)
        self.assertEqual(self.lauf("reset", "--confirm")[0], 0)
        self.assertEqual(ziel.read_bytes(), inhalt)
        self.assertFalse(self.p.is_symlink())

    def test_nur_als_besitzer_des_ordners(self):
        jc.add_device("Handy", "android", "192.168.1.50")
        self.p.write_bytes(b"kaputt")
        with mock.patch.object(nd.os, "geteuid", lambda: os.stat(self.p.parent).st_uid + 1):
            self.assertEqual(self.lauf("reset", "--confirm")[0], 2)
        self.assertEqual(self.p.read_bytes(), b"kaputt")

    def test_prune(self):
        did, token = jc.add_device("Alt", "web", "192.168.1.50")
        did2, token2 = jc.add_device("Frisch", "web", "192.168.1.50")
        jc.revoke_device(did)
        jc.revoke_device(did2)
        d = self.daten()
        d["_revoked"][nd.sha(token)]["at"] = "2020-01-01T00:00:00+01:00"
        d["_revoked"]["e" * 64] = {"id": "d_1", "at": "unlesbar"}
        self.p.write_text(json.dumps(d))
        self.assertEqual(self.lauf("prune", "--older-than-days", "1", "--confirm")[0], 2)
        self.assertEqual(self.lauf("prune", "--older-than-days", "365")[0], 2)
        self.assertEqual(self.lauf("prune", "--older-than-days", "365", "--confirm"), (0, "1 revocations removed.\n"))
        self.assertEqual(jc.device_auth(token).state, "unknown")
        self.assertEqual(jc.device_auth(token2).state, "revoked")


class Audit(Basis):
    def test_eine_zeile_kein_symlink(self):
        log = self.p.with_name("audit.log")
        nd.audit_line(log, "d_1", "Device token rotated")
        nd.audit_line(log, "d_1", "Device token rotated")
        zeilen = log.read_text().splitlines()
        self.assertEqual([z.split("\t")[1:] for z in zeilen], [["device:d_1", "Device token rotated"]] * 2)
        ziel = self.p.with_name("ziel")
        ziel.write_text("bleibt")
        log.unlink()
        log.symlink_to(ziel)
        with self.assertRaises(OSError):
            nd.audit_line(log, "d_1", "x")
        self.assertEqual(ziel.read_text(), "bleibt")


if __name__ == "__main__":
    unittest.main()
