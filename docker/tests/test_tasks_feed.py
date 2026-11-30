"""M10-11, M19-06, M22-12, M46-10: Ereignisstrom je Nutzer oder Gerät (nuorb_task_feed.py) und wartender Abruf
(tasks_api.py, ui_tasks.py). Geprüft wird vor allem: keine stille Lücke, nichts doppelt, nichts Fremdes, keine Inhalte."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import time
import unittest
from unittest import mock

import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient

from _lade import APP, lade, temp_ordner

T = temp_ordner("tasks-feed")
sys.path.insert(0, str(APP))
nt = lade("nuorb_tasks", APP / "nuorb_tasks.py", {})
nf = lade("nuorb_task_feed", APP / "nuorb_task_feed.py", {})      # an dieses nuorb_tasks gebunden
ta = lade("tasks_api", APP / "tasks_api.py", {})
ut = lade("ui_tasks_feed_test", APP / "ui_tasks.py", {})
A, B = "d_aaaaaaaaaaaa", "d_bbbbbbbbbbbb"
_n = [0]


class Uhr:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        self.t += 1
        return self.t


def neu():
    _n[0] += 1
    d = T / f"r{_n[0]}"
    d.mkdir()
    return nt.TaskStore(d / "tasks", clock=Uhr())


def anlegen(store, quelle, titel="Titel", **kw):
    with store.acting_as(quelle):
        return store.create(titel, "geheimer Auftrag", **kw).task["id"]


def kennungen(r):
    return [e["id"] for e in r["events"]]


class Strom(unittest.TestCase):
    def setUp(self):
        self.store = neu()
        self.feed = nf.TaskFeed(self.store)

    def holen(self, cursor, quelle="admin", **kw):
        r = self.feed.read(quelle, cursor, **kw)
        self.assertFalse(r["reset"], r.get("reason"))
        return r

    def test_erster_abruf_gibt_stand_und_zeiger(self):
        tid = anlegen(self.store, "admin")
        r = self.feed.read("admin")
        self.assertEqual((r["reset"], r["reason"], r["events"], r["more"]), (True, "no_cursor", [], False))
        self.assertEqual([(t["task"], t["seq"], t["state"]) for t in r["tasks"]], [(tid, 1, "queued")])
        self.store.transition(tid, "running", "run_start")
        r2 = self.holen(r["cursor"])
        self.assertEqual([(e["id"], e["kind"], e["state"]) for e in r2["events"]], [(f"{tid}:2", "state", "running")])
        self.assertEqual(self.holen(r2["cursor"])["events"], [])
        self.assertEqual(self.holen(r["cursor"])["events"], r2["events"], "gleicher Zeiger, gleiche Antwort")
        self.assertEqual([(p["task"], p["state"]) for p in r2["progress"]], [(tid, "running")])

    def test_seiten_ohne_luecke_und_ohne_doppelte(self):
        c = self.feed.read("admin")["cursor"]
        tids = [anlegen(self.store, "admin", f"T{i}") for i in range(7)]
        for t in tids:
            self.store.pause(t)
            self.store.resume(t)
        gesehen = []
        while True:
            r = self.holen(c, limit=4)
            gesehen += kennungen(r)
            c = r["cursor"]
            if not r["more"]:
                break
        self.assertEqual(sorted(gesehen), sorted(f"{t}:{s}" for t in tids for s in (1, 2, 3)))
        self.assertEqual(len(gesehen), len(set(gesehen)))

    def test_neustart_mitten_im_strom(self):
        c = self.feed.read("admin")["cursor"]
        tid = anlegen(self.store, "admin")
        c = self.holen(c)["cursor"]
        self.store.pause(tid)                        # Strom noch nicht nachgezogen: „Absturz“ genau hier
        feed = nf.TaskFeed(nt.TaskStore(self.store.root, clock=self.store.clock))
        r = feed.read("admin", c)
        self.assertEqual((r["reset"], kennungen(r)), (False, [f"{tid}:2"]))

    def test_absturz_beim_schreiben_des_stroms(self):
        c = self.feed.read("admin")["cursor"]
        tid = anlegen(self.store, "admin")
        with mock.patch.object(nf.fs, "write_at", side_effect=OSError("voll")):
            with self.assertRaises(OSError):
                self.feed.read("admin", c)
        self.assertEqual(kennungen(self.holen(c)), [f"{tid}:1"])

    def test_rotation_verliert_nichts(self):
        c = self.feed.read("admin")["cursor"]
        with mock.patch.object(nt, "ROTATE_AT", 600):
            tid = anlegen(self.store, "admin")
            soll = [1]
            for i in range(12):
                (self.store.resume if i % 2 else self.store.pause)(tid)
                with_cp = self.store.events(tid)[-1]["type"] == "checkpoint"
                soll.append(self.store._cache[tid][1].seq - int(with_cp))
            segmente = len(self.store.get(tid)["segments"])
            self.assertGreater(segmente, 2)
            self.assertLessEqual(segmente, nf.MAX_SEGMENTS)
            self.assertEqual([e["seq"] for e in self.holen(c)["events"]], soll)
        self.assertTrue(self.store.verify_chain(tid)["ok"])

    def test_zu_weit_zurueck_heisst_neu_laden(self):
        c = self.feed.read("admin")["cursor"]
        with mock.patch.object(nt, "ROTATE_AT", 300), mock.patch.object(nf, "MAX_SEGMENTS", 2):
            tid = anlegen(self.store, "admin")
            for i in range(12):
                (self.store.resume if i % 2 else self.store.pause)(tid)
            r = self.feed.read("admin", c)
        self.assertEqual((r["reset"], r["reason"], [t["task"] for t in r["tasks"]]), (True, "feed_rebuilt", [tid]))

    def test_aelter_als_der_aelteste_eintrag(self):
        tid = anlegen(self.store, "admin")
        c0 = c = self.feed.read("admin")["cursor"]
        with mock.patch.object(nf, "MAX_ENTRIES", 5):
            for i in range(8):
                (self.store.resume if i % 2 else self.store.pause)(tid)
                r = self.holen(c)
                self.assertEqual(len(r["events"]), 1)
                c = r["cursor"]
            r = self.feed.read("admin", c0)
            self.assertEqual((r["reset"], r["reason"]), (True, "cursor_expired"))
            d = json.loads((self.store.root / "feeds" / "admin.json").read_text())
            self.assertEqual(len(d["entries"]), 5)
            rand = f"{d['epoch']}.{d['base']}.{d['base_h']}"
            self.assertEqual(len(self.holen(rand)["events"]), 5, "genau der älteste gültige Zeiger")

    def test_ungueltige_zeiger(self):
        anlegen(self.store, "admin")
        c = self.feed.read("admin")["cursor"]
        e, n, h = c.split(".")
        for z, grund in (("quatsch", "cursor_invalid"), (f"{'0' * 16}.{n}.{h}", "feed_rebuilt"),
                         (f"{e}.999.{h}", "feed_rebuilt"), (f"{e}.{n}.{'0' * 16}", "feed_rebuilt"), ("", "no_cursor"),
                         (f"{e}.-1.{h}", "cursor_invalid")):
            r = self.feed.read("admin", z)
            self.assertEqual((r["reset"], r["reason"], r["cursor"]), (True, grund, c), z)

    def test_zurueckgespielte_sicherung(self):
        """Nach dem Zurückspielen laufen neue Ereignisse über die alte Nummer hinaus: ohne Kettenwert im Zeiger wäre
        das eine stille Lücke."""
        tid = anlegen(self.store, "admin")
        c = self.feed.read("admin")["cursor"]
        sicherung = self.store.root.parent / "sicherung"
        shutil.copytree(self.store.root, sicherung)
        self.store.pause(tid)
        c = self.holen(c)["cursor"]
        shutil.rmtree(self.store.root)
        shutil.copytree(sicherung, self.store.root)
        store = nt.TaskStore(self.store.root, clock=Uhr())
        feed = nf.TaskFeed(store)
        self.assertEqual(feed.read("admin", c)["reason"], "feed_rebuilt")
        store.cancel(tid)
        r = feed.read("admin", c)
        self.assertEqual((r["reset"], r["reason"], r["tasks"][0]["state"]), (True, "feed_rebuilt", "cancelled"))

    def test_nur_die_aufgabe_zurueckgespielt(self):
        tid = anlegen(self.store, "admin")
        sicherung = self.store.root.parent / "eine"
        shutil.copytree(self.store.root / tid, sicherung)
        self.store.pause(tid)
        c = self.feed.read("admin")["cursor"]
        shutil.rmtree(self.store.root / tid)
        shutil.copytree(sicherung, self.store.root / tid)
        p = self.store.root / "feeds" / "admin.json"
        strom = p.read_bytes()
        for gleich_lang in (False, True):            # kürzer als übernommen, dann gleich lang, aber anderer Inhalt
            store = nt.TaskStore(self.store.root, clock=Uhr())
            if gleich_lang:
                store.cancel(tid)
                p.write_bytes(strom)
            self.assertEqual(nf.TaskFeed(store).read("admin", c)["reason"], "feed_rebuilt")

    def test_beschaedigter_oder_fehlender_strom(self):
        tid = anlegen(self.store, "admin")
        p = self.store.root / "feeds" / "admin.json"
        for kaputt in (b"{", b"[]", b"null", b'{"v":1}', None, "eintrag"):
            c = self.feed.read("admin")["cursor"]
            (self.store.pause if self.store.get(tid)["state"] == "queued" else self.store.resume)(tid)
            c2 = self.holen(c)["cursor"]
            if kaputt is None:
                p.unlink()
            elif kaputt == "eintrag":
                d = json.loads(p.read_text())
                d["entries"][-1]["state"] = "completed"
                p.write_text(json.dumps(d))
            else:
                p.write_bytes(kaputt)
            for z in (c, c2):
                self.assertEqual(self.feed.read("admin", z)["reason"], "feed_rebuilt", kaputt)

    def test_unsichere_datei_wird_nicht_benutzt(self):
        self.feed.read("admin")
        p = self.store.root / "feeds" / "admin.json"
        self.assertEqual((p.stat().st_mode & 0o777, p.parent.stat().st_mode & 0o777), (0o600, 0o700))
        os.chmod(p, 0o644)
        with self.assertRaises(OSError):
            self.feed.read("admin")
        p.unlink()
        ziel = self.store.root.parent / "ziel.json"
        ziel.write_text("{}")
        p.symlink_to(ziel)
        with self.assertRaises(OSError):
            self.feed.read("admin")
        self.assertEqual(ziel.read_text(), "{}")
        with self.assertRaises(nt.TaskError):
            self.feed.read("device:../x")

    def test_gesperrt_entsperrt_und_verschoben(self):
        tid, rest = anlegen(self.store, "admin"), anlegen(self.store, "admin")
        c = self.feed.read("admin")["cursor"]
        p = self.store.root / tid / "state.json"
        gut = p.read_bytes()
        p.write_bytes(b"{")
        r = self.holen(c)
        self.assertEqual([(e["task"], e["kind"]) for e in r["events"]], [(tid, "unavailable")])
        self.assertEqual(self.holen(r["cursor"])["events"], [], "nur einmal melden")
        p.write_bytes(gut)
        self.store.pause(tid)
        r = self.holen(r["cursor"])
        self.assertEqual([e["kind"] for e in r["events"]], ["available", "state"], "danach lückenlos weiter")
        self.assertEqual(len(set(kennungen(r))), 2)
        p.write_bytes(b"{")
        c = self.holen(r["cursor"])["cursor"]
        self.store.quarantine(tid, confirm=True)
        r = self.holen(c)
        self.assertEqual([(e["task"], e["kind"]) for e in r["events"]], [(tid, "removed")])
        self.store.pause(rest)
        self.assertEqual(kennungen(self.holen(r["cursor"])), [f"{rest}:2"])

    def test_viel_text_ohne_eintrag(self):
        tid = anlegen(self.store, "admin")
        self.store.transition(tid, "running", "run_start")
        c = self.feed.read("admin")["cursor"]
        p = self.store.root / "feeds" / "admin.json"
        vorher = p.read_bytes()
        for _ in range(5):
            self.store.record(tid, [{"type": "output", "data": {"text": "x"}}])
        self.assertEqual(self.holen(c)["events"], [])
        self.assertEqual(p.read_bytes(), vorher, "ohne Ereignis kein Schreiben")
        with mock.patch.object(nf, "LAG", 3):
            self.assertEqual(self.holen(c)["cursor"], c, "Stelle gespeichert, Zeiger bleibt gültig")
        self.assertNotEqual(p.read_bytes(), vorher)
        self.store.pause(tid)
        self.assertEqual(len(self.holen(c)["events"]), 1)

    def test_zurueckgestellte_uhr_behaelt_die_reihenfolge(self):
        c = self.feed.read("admin")["cursor"]
        tid = anlegen(self.store, "admin")
        self.store.clock.t = 1.0
        self.store.pause(tid)
        self.assertEqual([e["seq"] for e in self.holen(c)["events"]], [1, 2])


class Arten(unittest.TestCase):
    def setUp(self):
        self.store = neu()
        self.feed = nf.TaskFeed(self.store)
        self.c = self.feed.read("admin")["cursor"]

    def arten(self):
        r = self.feed.read("admin", self.c)
        self.assertFalse(r["reset"])
        self.c = r["cursor"]
        return r["events"]

    def test_freigabe_rueckfrage_budget_ende(self):
        fake = nt.FakeTransport()
        ad = nt.HermesRunsAdapter(self.store, fake)
        tid = anlegen(self.store, "admin", budget={"max_tool_calls": 1})
        ad.start(tid)
        rid = self.store.get(tid)["run_id"]
        ev = lambda seq, **e: ad.handle_event(tid, {"run_id": rid, "seq": seq, **e})
        self.assertEqual([e["kind"] for e in self.arten()], ["created", "state"])
        ev(0, event="approval.request", prompt_id="q", execution_generation=1, command="geheimer Befehl")
        e = self.arten()[0]
        self.assertEqual((e["kind"], e["kinds"], e["state"], e["notify"]),
                         ("approval_needed", ["approval_needed", "state"], "waiting_for_approval", True))
        ev(1, event="approval.settled")
        self.assertEqual([x["kinds"] for x in self.arten()], [["state", "approval_settled"]])
        ev(2, event="clarify.request", prompt_id="c", execution_generation=1, question="geheime Frage", choices=["x"])
        self.assertEqual(self.arten()[0]["kind"], "input_needed")
        ev(3, event="clarify.settled")
        ev(4, event="tool.started", tool="a", tool_call_id="1", preview="geheime Vorschau")
        ev(5, event="tool.started", tool="a", tool_call_id="2", preview="x")
        e = self.arten()[-1]
        self.assertEqual((e["kind"], e["reason"], e["state"], e["notify"]), ("budget", "budget_tool_calls", "paused", True))

    def test_schleife_und_archiv(self):
        tid = anlegen(self.store, "admin")
        self.store.transition(tid, "running", "run_start")
        self.store.record(tid, [{"type": "loop.call", "data": {"c": "a" * 16, "r": "", "f": 0, "i": ""}}])
        self.arten()
        treffer = {"kind": "repeat", "count": 9, "limit": 5, "level": 1}
        self.store.record_loop(tid, 1, None, confirmed=True)          # widerlegter Verdacht: kein Ereignis
        self.assertEqual(self.arten(), [])
        self.store.record_loop(tid, 1, treffer, confirmed=False)
        self.store.record_loop(tid, 1, treffer, confirmed=True)       # immer noch dieselbe Markierung
        self.assertEqual([e["kind"] for e in self.arten()], ["loop_suspected"])
        self.store.record_loop(tid, 1, None, confirmed=True)
        self.assertEqual([e["kind"] for e in self.arten()], ["loop_cleared"])
        self.store.record_loop(tid, 1, {**treffer, "level": 2}, confirmed=True)
        e = self.arten()[0]
        self.assertEqual((e["kind"], e["state"], e["reason"]), ("loop_paused", "paused", "loop_detected"))
        self.store.archive(tid)
        self.assertEqual([e["kind"] for e in self.arten()], ["archived"])
        self.assertEqual(self.feed.read("admin")["tasks"], [], "Archivierte gehören nicht zum Stand")

    def test_selbst_pausiert_wird_nicht_gemeldet(self):
        tid = anlegen(self.store, "admin")
        self.arten()
        self.store.pause(tid)
        self.store.resume(tid)
        self.assertEqual([(e["state"], e["notify"]) for e in self.arten()], [("paused", False), ("queued", False)])

    def test_keine_inhalte_und_titel_abschaltbar(self):
        tid = anlegen(self.store, "admin", "Kündi‮gung\n\x07 schreiben " + "x" * 120)
        self.store.set_blocked(tid, "geheimer Sperrgrund")
        self.store.transition(tid, "running", "Freitext als Grund!")
        self.store.transition(tid, "failed", "hermes_failed", error="geheimer Fehler")
        vor = self.c
        e = self.arten()
        self.assertEqual([x["reason"] for x in e], [None, None, "other", "hermes_failed"])
        self.assertTrue(e[0]["title"].startswith("Kündi gung schreiben xx"))
        self.assertEqual(len(e[0]["title"]), nf.TITLE_MAX)
        self.assertTrue(e[3]["text"]["de"].endswith(": Fehlgeschlagen") and e[3]["notify"])
        for r in (self.feed.read("admin", vor), self.feed.read("admin")):
            self.assertNotRegex(json.dumps(r, ensure_ascii=False), "geheim|Freitext")
        datei = (self.store.root / "feeds" / "admin.json").read_text()
        self.assertNotRegex(datei, "geheim|Freitext|Kündi|schreiben")
        ohne = nf.TaskFeed(self.store, titles=False)
        for r in (self.feed.read("admin", vor, titles=False), ohne.read("admin", vor, titles=True),
                  ohne.read("admin"), self.feed.read("admin", titles=False)):
            self.assertFalse(r["titles"])
            self.assertNotIn("schreiben", json.dumps(r))
        self.assertEqual(ohne.read("admin", vor)["events"][3]["text"]["de"], "Aufgabe: Fehlgeschlagen")


class Geraete(unittest.TestCase):
    def setUp(self):
        self.store = neu()
        self.devices = {A: {}, B: {}}
        self.svc = ta.TasksService(self.store, None, device_info=lambda d: self.devices.get(d))
        app = FastAPI()
        app.router.routes.extend(ta.build_routes(self.svc))
        self.app, self.c = app, TestClient(app)

    def get(self, did, **params):
        return self.c.get("/internal/tasks/feed", params=params, headers={"x-nuorb-device": did})

    def test_nur_eigene_und_keine_spur_von_fremden(self):
        ta_, tb = anlegen(self.store, f"device:{A}", "von A"), anlegen(self.store, f"device:{B}", "von B")
        tadm = anlegen(self.store, "admin", "Admin")
        ra = self.get(A).json()
        self.assertEqual([t["task"] for t in ra["tasks"]], [ta_])
        datei = self.store.root / "feeds" / f"{A}.json"
        vorher = datei.read_bytes()
        for t in (tb, tadm):
            self.store.pause(t)
            self.store.cancel(t)
        r = self.get(A, cursor=ra["cursor"]).json()
        self.assertEqual((r["events"], r["cursor"], r["reset"]), ([], ra["cursor"], False), "auch keine Nummer springt")
        self.assertEqual(datei.read_bytes(), vorher)
        for t in (tb, tadm):
            self.assertNotIn(t, json.dumps(self.get(A).json()))
        rb = self.get(B, cursor=ra["cursor"]).json()      # fremder Zeiger nützt nichts
        self.assertEqual((rb["reset"], [t["task"] for t in rb["tasks"]]), (True, [tb]))
        self.store.pause(ta_)
        self.assertEqual(kennungen(self.get(A, cursor=ra["cursor"]).json()), [f"{ta_}:2"])
        adm = self.c.get("/api/tasks/feed").json()
        self.assertEqual({t["task"] for t in adm["tasks"]}, {ta_, tb, tadm})

    def test_fremde_gesperrte_aufgabe_unsichtbar_eigene_gemeldet(self):
        eigene, fremde = anlegen(self.store, f"device:{A}"), anlegen(self.store, f"device:{B}")
        c = self.get(A).json()["cursor"]
        for t in (eigene, fremde):
            (self.store.root / t / "state.json").write_bytes(b"{")
        r = self.get(A, cursor=c).json()
        self.assertEqual([(e["task"], e["kind"]) for e in r["events"]], [(eigene, "unavailable")])
        self.assertNotIn("title", r["events"][0])

    def test_ohne_kopplung_und_falsche_werte(self):
        self.assertEqual(self.get("d_cccccccccccc").status_code, 403)
        self.assertEqual(self.c.get("/internal/tasks/feed").status_code, 403)
        for p in ({"limit": "x"}, {"limit": 0}, {"limit": 201}, {"wait": 21}, {"wait": -1}, {"wait": "nan"}):
            self.assertEqual(self.get(A, **p).status_code, 400, p)
        c = self.get(A).json()["cursor"]
        del self.devices[A]
        self.assertEqual(self.get(A, cursor=c).status_code, 403, "entkoppelt")

    def test_titel_aus_tasks_json(self):
        d = T / f"conf-titel{_n[0]}"
        d.mkdir()
        self.assertTrue(ta.load_config(d)["notify_titles"])
        for wert, soll in (("false", False), ("true", True), ('"ja"', False), ("null", False)):
            (d / "tasks.json").write_text(f'{{"notify_titles": {wert}}}')
            self.assertIs(ta.load_config(d)["notify_titles"], soll, wert)

    def test_weiterleitung_der_oberflaeche(self):
        tok = T / "feed.token"
        tok.write_text("tok")
        fwd = ut.Forwarder("https://127.0.0.1:8444", tok, transport=httpx.ASGITransport(app=self.app))
        did = [A]
        ui = FastAPI()
        ui.router.routes.extend(ut.routes(fwd, lambda r: did[0]))
        c = TestClient(ui)
        tid = anlegen(self.store, f"device:{A}")
        r = c.get("/api/tasks/feed")
        self.assertEqual((r.status_code, r.headers["cache-control"]), (200, "no-store"))
        self.store.pause(tid)
        r = c.get("/api/tasks/feed", params={"cursor": r.json()["cursor"], "limit": 5, "wait": 0, "titles": 0}).json()
        self.assertEqual((kennungen(r), r["titles"]), ([f"{tid}:2"], False))
        self.assertEqual(c.get("/api/tasks/feed", params={"cursor": "alt-und-kaputt"}).json()["reason"], "cursor_invalid")
        for p in ({"cursor": "../x"}, {"cursor": "a" * 81}, {"limit": "9999"}, {"wait": "1.5"}, {"titles": "ja"}):
            self.assertEqual(c.get("/api/tasks/feed", params=p).status_code, 400, p)
        self.assertLess(ta.FEED_WAIT_MAX, fwd.timeout)
        did[0] = None
        self.assertEqual(c.get("/api/tasks/feed").status_code, 403)


class Anfrage:
    weg = False

    async def is_disconnected(self):
        return self.weg


class Warten(unittest.TestCase):
    def setUp(self):
        self.store = neu()
        self.svc = ta.TasksService(self.store, None, device_info=lambda d: {} if d == A else None)
        self.tid = anlegen(self.store, f"device:{A}")
        self.cursor = self.svc.feed(f"device:{A}", None, 10, True)["cursor"]
        p = mock.patch.object(ta, "FEED_POLL", 0.01)
        p.start()
        self.addCleanup(p.stop)
        self.gelesen = 0

    async def read(self):
        self.gelesen += 1
        return await ta._call(self.svc.feed, f"device:{A}", self.cursor, 10, True)

    def warte(self, waiters, wait, req=None):
        return ta.feed_wait(req or Anfrage(), waiters, A, wait, self.read, self.svc.feed_revision)

    def test_kommt_sobald_etwas_passiert(self):
        async def lauf():
            w = ta.FeedWaiters()
            t = asyncio.create_task(self.warte(w, 10))
            await asyncio.sleep(0.1)
            self.assertEqual(self.gelesen, 1, "ohne Änderung wird nicht gelesen")
            await asyncio.to_thread(self.store.pause, self.tid)
            r = await asyncio.wait_for(t, 5)
            self.assertEqual(kennungen(r), [f"{self.tid}:2"])
            self.assertEqual(w.slots, {})
        asyncio.run(lauf())

    def test_zeit_um_und_client_weg(self):
        async def lauf():
            w = ta.FeedWaiters()
            start = time.monotonic()
            r = await self.warte(w, 0.1)
            self.assertEqual((r["events"], r["cursor"]), ([], self.cursor))
            self.assertLess(time.monotonic() - start, 3)
            self.assertEqual(self.gelesen, 2, "am Ende noch einmal gelesen")
            req = Anfrage()
            t = asyncio.create_task(self.warte(w, 10, req))
            await asyncio.sleep(0.05)
            req.weg = True
            await asyncio.wait_for(t, 3)
            self.assertEqual(w.slots, {})
        asyncio.run(lauf())

    def test_neuer_abruf_loest_den_aeltesten_ab_und_obergrenze(self):
        async def lauf():
            w = ta.FeedWaiters(per_source=2, total=2)
            alle = []
            for _ in range(3):
                alle.append(asyncio.create_task(self.warte(w, 10)))
                await asyncio.sleep(0.05)
            await asyncio.wait_for(alle[0], 3)
            self.assertFalse(alle[1].done() or alle[2].done())
            r = await ta.feed_wait(Anfrage(), w, "admin", 10, self.read, self.svc.feed_revision)
            self.assertEqual(r["retry_after_s"], ta.FEED_RETRY, "voll: sofort eine Antwort")
            self.assertEqual({k: len(v) for k, v in w.slots.items()}, {A: 2})
            await asyncio.to_thread(self.store.pause, self.tid)
            for t in alle[1:]:
                self.assertEqual(len((await asyncio.wait_for(t, 3))["events"]), 1)
            self.assertEqual(w.slots, {})
        asyncio.run(lauf())

    def test_entkoppelt_waehrend_des_wartens(self):
        async def lauf():
            w = ta.FeedWaiters()
            t = asyncio.create_task(self.warte(w, 10))
            await asyncio.sleep(0.05)
            self.svc.device_info = lambda d: None
            await asyncio.to_thread(self.store.pause, self.tid)
            self.assertEqual((await asyncio.wait_for(t, 3)).status_code, 403)
            self.assertEqual(w.slots, {})
        asyncio.run(lauf())

    def test_viele_wartende_belegen_keinen_thread(self):
        async def lauf():
            w = ta.FeedWaiters(per_source=100, total=100)
            alle = [asyncio.create_task(self.warte(w, 10)) for _ in range(60)]
            await asyncio.sleep(0.2)
            start = time.monotonic()
            await asyncio.wait_for(asyncio.to_thread(self.svc.list), 5)    # der Pool ist frei
            self.assertLess(time.monotonic() - start, 3)
            await asyncio.to_thread(self.store.pause, self.tid)
            for r in await asyncio.wait_for(asyncio.gather(*alle), 10):
                self.assertEqual(len(r["events"]), 1)
        asyncio.run(lauf())


if __name__ == "__main__":
    unittest.main()
