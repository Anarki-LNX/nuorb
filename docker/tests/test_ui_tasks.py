"""Coding-Bereich Phase 1: Weiterleitung /api/tasks der Oberfläche an /internal/tasks des Panels (ui_tasks.py).
Fake-Panel: die echten Routen aus tasks_api.py hinter einer Mini-Middleware wie der des Panels (internes Token,
X-NuOrb-Device). Kein Netz: httpx.ASGITransport bzw. MockTransport."""
from __future__ import annotations

import sys
import unittest

import httpx
from fastapi import FastAPI, Request
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from _lade import APP, lade, temp_ordner

T = temp_ordner("ui-tasks")
sys.path.insert(0, str(APP))
nt = lade("nuorb_tasks", APP / "nuorb_tasks.py", {})
ta = lade("tasks_api", APP / "tasks_api.py", {})
ut = lade("ui_tasks_test", APP / "ui_tasks.py", {})
DEV, TOKEN, PID = "d_0123456789ab", "geheim-intern-123", "p_00112233445566aa"


def fake_panel(seen: list):
    store = nt.TaskStore(T / "panel-tasks")
    runner = ta.TaskRunner(store, nt.FakeTransport([[{"event": "run.completed"}]] * 3))
    runner.start(thread=False)
    svc = ta.TasksService(store, runner, device_info=lambda d: {"coding": True} if d == DEV else None, project_known=lambda p: p == PID,
                          project_list=lambda: [{"id": PID, "name": "Web", "kind": "sandbox", "path": "web", "archived": False},
                                                {"id": "p_00112233445566bb", "name": "Alt", "kind": "local", "archived": True}])
    app = FastAPI()

    @app.middleware("http")
    async def guard(request: Request, call_next):   # wie das Panel für /internal/: Token Pflicht
        seen.append({"path": request.url.path, "query": request.url.query,
                     "token": request.headers.get("x-nuorb-internal"), "device": request.headers.get("x-nuorb-device")})
        if not request.url.path.startswith("/internal/") or request.headers.get("x-nuorb-internal") != TOKEN:
            return JSONResponse({"detail": "Nicht erlaubt."}, status_code=403)
        return await call_next(request)
    app.router.routes.extend(ta.build_routes(svc))
    app.state.runner = runner
    return app, store


class Weiterleitung(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seen: list = []
        panel, cls.store = fake_panel(cls.seen)
        cls.panel = panel
        tok = T / "internal.token"
        tok.write_text(TOKEN + "\n")
        cls.fwd = ut.Forwarder("https://127.0.0.1:8444", tok, transport=httpx.ASGITransport(app=panel))
        cls.device = {"id": DEV}
        ui = FastAPI()
        ui.router.routes.extend(ut.routes(cls.fwd, lambda r: cls.device["id"]))
        cls.c = TestClient(ui)

    def setUp(self):
        self.device["id"] = DEV
        self.seen.clear()

    def test_ablauf_mit_geraet_als_quelle(self):
        c = self.c
        r = c.post("/api/tasks", json={"title": "Vom Handy", "prompt": "P", "project": PID, "key": "u-1"})
        self.assertEqual(r.status_code, 200, r.text)
        t = r.json()["task"]
        self.assertEqual((t["created_by"], t["project"]), (f"device:{DEV}", PID))
        self.assertEqual(self.seen[-1], {"path": "/internal/tasks", "query": "", "token": TOKEN, "device": DEV})
        self.assertTrue(c.post("/api/tasks", json={"title": "Vom Handy", "prompt": "P", "project": PID, "key": "u-1"}).json()["replayed"])
        lst = c.get(f"/api/tasks?project={PID}").json()
        self.assertEqual([x["id"] for x in lst["tasks"]], [t["id"]])
        self.assertEqual(self.seen[-1]["query"], f"project={PID}")
        d = c.get(f"/api/tasks/{t['id']}?limit=5")
        self.assertEqual(d.status_code, 200)
        self.assertEqual(d.headers["cache-control"], "no-store")
        r = c.post(f"/api/tasks/{t['id']}/pause", json={})
        self.assertEqual(r.json()["task"]["state"], "paused")
        cmd = [v for v in self.store.get(t["id"])["commands"].values() if v["cmd"] == "pause"][0]
        self.assertEqual(cmd["source"], f"device:{DEV}")
        self.assertEqual(c.post(f"/api/tasks/{t['id']}/pause", json={}).status_code, 409)   # Fehler des Panels kommt durch

    def test_freigabe_mit_neuen_feldnamen_und_abgleich(self):
        runner = self.panel.state.runner
        fake = runner.adapter.transport
        fake.scripts.insert(0, [{"event": "approval.request", "prompt_id": "q1", "execution_generation": 2,
                                 "command": "rm -r x"}])
        tid = self.c.post("/api/tasks", json={"title": "Freigabe", "prompt": "P", "kind": "general"}).json()["task"]["id"]
        for _ in range(3):
            runner.step()
            runner.join_pumps()
        self.assertEqual(self.store.get(tid)["state"], "waiting_for_approval")
        r = self.c.post(f"/api/tasks/{tid}/approval", json={"decision": "once", "request_id": "falsch"})
        self.assertEqual((r.status_code, r.json()["code"]), (409, "approval_mismatch"))
        r = self.c.post(f"/api/tasks/{tid}/approval", json={"decision": "once", "choice": "deny", "request_id": "q1"})
        self.assertEqual(r.status_code, 400)
        self.assertFalse([c for c in fake.calls if c[0] == "approval"])
        r = self.c.post(f"/api/tasks/{tid}/approval", json={"decision": "deny", "request_id": "q1",
                                                            "execution_generation": 2, "idempotency_key": "app-1"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.store.get(tid)["commands"]["app-1"]["source"], f"device:{DEV}")
        self.assertEqual([c[2]["choice"] for c in fake.calls if c[0] == "approval"], ["deny"])

    def test_unbekanntes_projekt_vom_panel_abgelehnt(self):
        r = self.c.post("/api/tasks", json={"title": "x", "prompt": "P", "project": "p_ffffffffffffffff"})
        self.assertEqual(r.status_code, 404)

    def test_ohne_geraet_nichts(self):
        for did in (None, "internal", "d_xyz", ""):
            self.device["id"] = did
            self.seen.clear()
            self.assertEqual(self.c.get("/api/tasks").status_code, 403)
            self.assertEqual(self.c.post("/api/tasks", json={"title": "t", "prompt": "p"}).status_code, 403)
            self.assertEqual(self.seen, [], "ohne Gerät wird das Panel nicht gefragt")

    def test_entkoppeltes_geraet_lehnt_das_panel_ab(self):
        self.device["id"] = "d_ffffffffffff"           # Form stimmt, im Panel nicht (mehr) gekoppelt
        self.assertEqual(self.c.get("/api/tasks").status_code, 403)
        self.assertEqual(self.seen[-1]["device"], "d_ffffffffffff")

    def test_keine_quarantaene_und_nur_gueltige_pfade(self):
        c = self.c
        self.assertEqual(c.post("/api/tasks/t_0000000000000000/quarantine", json={"confirm": True}).status_code, 404)
        self.assertEqual(c.post("/api/tasks/t_0000000000000000/sprengen", json={}).status_code, 404)
        self.assertEqual(c.get("/api/tasks/nicht-gueltig").status_code, 404)
        self.assertEqual(c.get("/api/tasks?project=../x").status_code, 400)
        self.assertEqual(c.get("/api/tasks/t_0000000000000000?limit=99999").status_code, 400)
        self.assertEqual(self.seen, [])

    def test_koerper(self):
        c = self.c
        self.assertEqual(c.post("/api/tasks", content=b"[1]", headers={"content-type": "application/json"}).status_code, 400)
        self.assertEqual(c.post("/api/tasks", content=b"{kaputt", headers={"content-type": "application/json"}).status_code, 400)
        groß = b'{"title":"t","prompt":"' + b"x" * (70 << 10) + b'"}'
        self.assertEqual(c.post("/api/tasks", content=groß, headers={"content-type": "application/json"}).status_code, 400)
        self.assertEqual(self.seen, [])


class Fehlerfaelle(unittest.TestCase):
    def _client(self, fwd):
        ui = FastAPI()
        ui.router.routes.extend(ut.routes(fwd, lambda r: DEV))
        return TestClient(ui)

    def test_token_fehlt(self):
        c = self._client(ut.Forwarder("https://127.0.0.1:8444", T / "fehlt.token",
                                      transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))))
        r = c.get("/api/tasks")
        self.assertEqual((r.status_code, r.json()["code"]), (503, "admin_not_ready"))

    def test_panel_nicht_erreichbar(self):
        tok = T / "t2.token"
        tok.write_text(TOKEN)

        def kaputt(request):
            raise httpx.ConnectError("weg", request=request)
        c = self._client(ut.Forwarder("https://127.0.0.1:8444", tok, transport=httpx.MockTransport(kaputt)))
        r = c.get("/api/tasks")
        self.assertEqual((r.status_code, r.json()["code"]), (503, "admin_unreachable"))

    def test_kopf_und_ziel(self):
        tok = T / "t3.token"
        tok.write_text(TOKEN)
        got = []

        def panel(request):
            got.append(request)
            return httpx.Response(200, text="kein json")
        c = self._client(ut.Forwarder("https://127.0.0.1:8444/", tok, transport=httpx.MockTransport(panel)))
        r = c.post("/api/tasks/t_0000000000000000/approval", json={"choice": "once"},
                   headers={"x-nuorb-internal": "vom-client", "x-nuorb-device": "d_ffffffffffff"})
        self.assertEqual(r.json(), {"detail": "kein json"})
        q = got[0]
        self.assertEqual(str(q.url), "https://127.0.0.1:8444/internal/tasks/t_0000000000000000/approval")
        self.assertEqual((q.headers["x-nuorb-internal"], q.headers["x-nuorb-device"]), (TOKEN, DEV),
                         "Token und Gerät setzt der Server, nie der Client")


if __name__ == "__main__":
    unittest.main()
