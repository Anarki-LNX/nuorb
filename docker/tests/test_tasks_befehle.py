"""Befunde der Android-Sitzung: Antworten an genau die gezeigte Rückfrage, Wiederholungen mit gespeichertem Ergebnis,
getrennte Fehlercodes für „nicht gesendet“ und „Ausgang unklar“, technische Fehler der Geräteprüfung (503 statt 403)."""
from __future__ import annotations

import sys
import threading
import types
import unittest

import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient

from _lade import APP, lade, temp_ordner

T = temp_ordner("tasks-befehle")
sys.path.insert(0, str(APP))
nt = lade("nuorb_tasks", APP / "nuorb_tasks.py", {})
for _name in ("nuorb_task_feed", "nuorb_task_report"):
    lade(_name, APP / f"{_name}.py", {})
ta = lade("tasks_api", APP / "tasks_api.py", {})
ut = lade("ui_tasks_befehle_test", APP / "ui_tasks.py", {})
DEV = "d_0123456789ab"
_n = [0]


def frage(rid, gen=3):
    return {"event": "clarify.request", "prompt_id": rid, "execution_generation": gen, "question": "?", "choices": []}


class Basis(unittest.TestCase):
    def starten(self, *ereignisse):
        _n[0] += 1
        d = T / f"r{_n[0]}"
        d.mkdir()
        self.store, self.fake = nt.TaskStore(d / "tasks"), nt.FakeTransport([list(ereignisse)])
        self.r = ta.TaskRunner(self.store, self.fake)
        self.r.start(thread=False)
        app = FastAPI()
        app.router.routes.extend(ta.build_routes(ta.TasksService(self.store, self.r)))
        self.c = TestClient(app)
        self.tid = self.store.create("t", "p").task["id"]
        self.r.step()
        self.r.join_pumps()

    def post(self, action, **body):
        r = self.c.post(f"/api/tasks/{self.tid}/{action}", json=body)
        return r.status_code, r.json().get("code"), r.json()

    def gesendet(self, name):
        return [c for c in self.fake.calls if c[0] == name]


class Rueckfrage(Basis):
    def test_ohne_request_id_wird_nichts_gesendet(self):
        self.starten(frage("q1"))
        for body in ({}, {"request_id": ""}, {"request_id": None}, {"request_id": 1}, {"request_id": "q1",
                     "execution_generation": True}, {"request_id": "q1", "execution_generation": [3]}):
            self.assertEqual(self.post("answer", answer="ja", **body)[:2], (409, "approval_mismatch"), body)
        self.assertEqual((self.gesendet("clarify"), self.store.get(self.tid)["state"]), ([], "waiting_for_approval"))

    def test_antwort_trifft_nie_eine_neuere_frage(self):
        self.starten(frage("q1"), {"event": "clarify.settled"}, frage("q2", 4))
        self.assertEqual(self.store.get(self.tid)["pending_input"]["request_id"], "q2")
        self.assertEqual(self.post("answer", answer="ja", request_id="q1")[:2], (409, "approval_mismatch"))
        self.assertEqual(self.post("answer", answer="ja", request_id="q2", execution_generation=3)[:2],
                         (409, "approval_mismatch"))
        self.assertEqual(self.gesendet("clarify"), [])
        self.assertEqual(self.post("answer", answer="ja", request_id="q2", execution_generation="4")[0], 200)
        self.assertEqual(self.gesendet("clarify")[0][2], {"request_id": "q2", "execution_generation": 4, "answer": "ja"})

    def test_wechsel_zwischen_pruefung_und_sperre(self):
        self.starten(frage("q1"))
        ad, echt = self.r.adapter, self.store._run_command

        def dazwischen(*a, **k):
            self.store.record(self.tid, ad.map_event(self.store.get(self.tid), {"event": "clarify.settled"}))
            self.store.record(self.tid, ad.map_event(self.store.get(self.tid), frage("q2")))
            return echt(*a, **k)
        self.store._run_command = dazwischen
        self.assertEqual(self.post("answer", answer="ja", request_id="q1")[:2], (409, "approval_mismatch"))
        self.assertEqual(self.gesendet("clarify"), [])

    def test_wiederholung_nach_der_frage(self):
        self.starten(frage("q1"))
        body = {"answer": "ja", "request_id": "q1", "idempotency_key": "a1"}
        self.assertFalse(self.post("answer", **body)[2]["replayed"])
        for _ in range(2):      # die Frage ist erledigt, trotzdem kommt das frühere Ergebnis
            code, _, d = self.post("answer", **body)
            self.assertEqual((code, d["replayed"], d["accepted"]), (200, True, True))
            self.store = self.r.adapter.store = nt.TaskStore(self.store.root)
            self.starten_neu()
        self.assertEqual(self.post("answer", **{**body, "answer": "nein"})[:2], (409, "idempotency_conflict"))
        self.assertEqual(len(self.gesendet("clarify")), 1)

    def starten_neu(self):
        app = FastAPI()
        app.router.routes.extend(ta.build_routes(ta.TasksService(self.store, self.r)))
        self.c = TestClient(app)


class Ergebnis(Basis):
    def test_ablehnung_bleibt_ablehnung(self):
        for action, body in (("steer", {"text": "x"}), ("answer", {"answer": "x", "request_id": "q1"})):
            self.starten(*([frage("q1")] if action == "answer" else []))
            for kanal in ("fail_steer", "fail_clarify"):
                setattr(self.fake, kanal, nt.TransportError("HTTP 409", definite=True, status=409))
            self.assertEqual(self.post(action, **body, idempotency_key="k")[:2], (409, "not_accepted"))
            self.fake.fail_steer = self.fake.fail_clarify = None
            self.assertEqual(self.post(action, **body, idempotency_key="k")[:2], (409, "not_accepted"), action)
            self.store.cancel(self.tid)
            self.assertEqual(self.post(action, **body, idempotency_key="k")[:2], (409, "not_accepted"), "nach dem Ende")
            self.assertEqual(len(self.gesendet("steer") + self.gesendet("clarify")), 1)
            self.assertTrue(nt.TaskStore(self.store.root).verify_chain(self.tid)["ok"])

    def test_unklar_bleibt_unklar_und_wird_nicht_erneut_gesendet(self):
        self.starten()
        self.fake.fail_steer = nt.TransportError("timed out")
        for _ in range(2):
            self.assertEqual(self.post("steer", text="x", idempotency_key="k")[:2], (504, "outcome_unknown"))
            self.fake.fail_steer = None
        self.assertEqual(len(self.gesendet("steer")), 1)

    def test_accepted_false_von_hermes(self):
        self.starten()
        self.fake.steer = lambda run, text: {"accepted": False}
        for _ in range(2):
            self.assertEqual(self.post("steer", text="x", idempotency_key="k")[:2], (409, "not_accepted"))

    def test_rueckfrage_schon_anderswo_beantwortet(self):
        self.starten(frage("q1"))
        self.fake.clarify = lambda run, body: {"status": "already_resolved", "prompt_id": "q1"}
        self.assertEqual(self.post("answer", answer="x", request_id="q1")[:2], (409, "not_accepted"))

    def test_absturz_vor_dem_ergebnis_heisst_unklar(self):
        self.starten()
        self.fake.steer = lambda run, text: (_ for _ in ()).throw(RuntimeError("Absturz"))
        with self.assertRaises(RuntimeError):
            self.r.adapter.steer(self.tid, "x", key="k")
        del self.fake.steer
        self.assertEqual(self.post("steer", text="x", idempotency_key="k")[:2], (504, "outcome_unknown"))
        self.assertEqual(self.gesendet("steer"), [])

    def test_gleichzeitig_mit_gleichem_schluessel_nur_einmal(self):
        self.starten()
        drin, weiter = threading.Event(), threading.Event()
        echt = self.fake.steer

        def langsam(run, text):
            drin.set()
            weiter.wait(5)
            return echt(run, text)
        self.fake.steer = langsam
        erg = []
        th = threading.Thread(target=lambda: erg.append(self.r.adapter.steer(self.tid, "x", key="k")[1]))
        th.start()
        self.assertTrue(drin.wait(5))
        self.assertEqual(self.r.adapter.steer(self.tid, "x", key="k")[1], "unknown", "läuft noch")
        weiter.set()
        th.join(5)
        self.assertEqual((erg, self.r.adapter.steer(self.tid, "x", key="k")[1]), (["accepted"], "accepted"))
        self.assertEqual(len(self.gesendet("steer")), 1)

    def test_ergebnis_nur_einmal_und_nur_zu_bekannten_befehlen(self):
        self.starten()
        self.post("steer", text="x", idempotency_key="k")
        for d in ({"key": "k", "outcome": "rejected"}, {"key": "fremd", "outcome": "accepted"}, {"outcome": "x"}):
            with self.assertRaises(nt.Corrupt):
                self.store.record(self.tid, [{"type": "command.result", "data": d}])


class Oberflaeche(unittest.TestCase):
    def client(self, transport, device=lambda r: DEV):
        tok = T / "t.token"
        tok.write_text("tok")
        ui = FastAPI()
        ui.router.routes.extend(ut.routes(ut.Forwarder("https://127.0.0.1:8444", tok, transport=transport), device))
        return TestClient(ui)

    def test_nicht_gesendet_und_unklar_getrennt(self):
        tid = "t_" + "0" * 16
        for fehler, schreiben in ((httpx.ConnectError, (503, "admin_unreachable")),
                                  (httpx.ConnectTimeout, (503, "admin_unreachable")),
                                  (httpx.PoolTimeout, (503, "admin_unreachable")),
                                  (httpx.ReadTimeout, (504, "admin_outcome_unknown")),
                                  (httpx.WriteTimeout, (504, "admin_outcome_unknown")),
                                  (httpx.ReadError, (504, "admin_outcome_unknown")),
                                  (httpx.RemoteProtocolError, (504, "admin_outcome_unknown"))):
            def kaputt(request, fehler=fehler):
                raise fehler("weg", request=request)
            c = self.client(httpx.MockTransport(kaputt))
            for r in (c.post("/api/tasks", json={}), c.post(f"/api/tasks/{tid}/steer", json={"text": "x"})):
                self.assertEqual((r.status_code, r.json()["code"]), schreiben, fehler)
            r = c.get("/api/tasks")
            self.assertEqual((r.status_code, r.json()["code"]), (503, "admin_unreachable"), "Lesen ändert nichts")

    def test_geraetepruefung_kaputt_ist_503(self):
        def kaputt(request):
            raise OSError("devices.json")
        tid, gefragt = "t_" + "0" * 16, []
        transport = httpx.MockTransport(lambda r: gefragt.append(r) or httpx.Response(200, json={}))
        for device, soll in ((kaputt, (503, "device_check_failed")), (lambda r: None, (403, "device_required"))):
            c = self.client(transport, device)
            for r in (c.get("/api/tasks"), c.post("/api/tasks", json={}), c.get("/api/projects"), c.get("/api/tasks/feed"),
                      c.get(f"/api/tasks/{tid}"), c.get(f"/api/tasks/{tid}/sessions"), c.get(f"/api/tasks/{tid}/report"),
                      c.post(f"/api/tasks/{tid}/pause", json={})):
                self.assertEqual((r.status_code, r.json()["code"]), soll)
        self.assertEqual(gefragt, [])

    def test_widerruf_kommt_unveraendert_an(self):
        from starlette.responses import JSONResponse

        class DeviceError(Exception):       # wie in nuorb-ui/server.py
            def response(self):
                return JSONResponse({"detail": "pairing_required", "code": "device_revoked"}, status_code=401)

        def widerrufen(request):
            raise DeviceError
        r = self.client(httpx.MockTransport(lambda r: httpx.Response(200, json={})), widerrufen).get("/api/tasks/feed")
        self.assertEqual((r.status_code, r.json()["code"]), (401, "device_revoked"))

    def test_panel_unterscheidet_nicht_gekoppelt_und_nicht_lesbar(self):
        f = T / "devices.json"
        info = ta._device_info(types.SimpleNamespace(DEVICES_FILE=f))
        self.assertIsNone(info(DEV), "keine Datei: nichts gekoppelt")
        f.write_text('{"%s": {"coding": true, "token": "x"}}' % DEV)   # ohne Token ist die Liste ungültig
        self.assertTrue(info(DEV)["coding"])
        self.assertIsNone(info("d_ffffffffffff"))
        store = nt.TaskStore(T / "panel-tasks")
        app = FastAPI()
        app.router.routes.extend(ta.build_routes(ta.TasksService(store, None, device_info=info)))
        c = TestClient(app)
        for inhalt, code in (("{", 503), ("[]", 503), ("{}", 403)):
            f.write_text(inhalt)
            self.assertEqual(c.get("/internal/tasks", headers={"x-nuorb-device": DEV}).status_code, code, inhalt)


if __name__ == "__main__":
    unittest.main()
