"""Review P2, P3, P6 (docs/ngen/p0/review-phase1.md): Geräte sehen und steuern nur eigene Aufgaben, Freigaben und
Projekt-Aufgaben nur Admin oder Gerät mit Recht „coding“, fremde Aufgabe = 404; Obergrenzen und Rate-Limit (429);
list() aus dem Index ohne Vollprüfung; Weiterleitung der Oberfläche nur an Loopback mit geprüftem TLS;
GET /api/projects für Geräte (nur mit „coding“, nur id/name/kind)."""
from __future__ import annotations

import json
import shutil
import ssl
import subprocess
import sys
import unittest

import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient

from _lade import APP, lade, temp_ordner

T = temp_ordner("tasks-access")
sys.path.insert(0, str(APP))
nt = lade("nuorb_tasks", APP / "nuorb_tasks.py", {})
ta = lade("tasks_api", APP / "tasks_api.py", {})
ut = lade("ui_tasks_access_test", APP / "ui_tasks.py", {})
A, B, C = "d_aaaaaaaaaaaa", "d_bbbbbbbbbbbb", "d_cccccccccccc"   # A, B gekoppelt ohne Recht, C mit „coding“
DEVICES = {A: {"coding": False}, B: {"coding": False}, C: {"coding": True}}
PID = "p_00000000000000c1"
PROJECTS = [{"id": PID, "name": "Web", "kind": "sandbox", "path": "web", "archived": False, "ino": 7},
            {"id": "p_00000000000000c2", "name": "Alt", "kind": "local", "path": "alt", "archived": True}]
_n = [0]


def neu(scripts=None, limits=None, clock=None):
    _n[0] += 1
    d = T / f"r{_n[0]}"
    d.mkdir()
    store = nt.TaskStore(d / "tasks")
    fake = nt.FakeTransport(scripts)
    r = ta.TaskRunner(store, fake)
    r.start(thread=False)
    svc = ta.TasksService(store, r, device_info=lambda did: DEVICES.get(did), project_known=lambda p: p == PID,
                          project_list=lambda: PROJECTS, limits=limits, clock=clock)
    app = FastAPI()
    app.router.routes.extend(ta.build_routes(svc))
    return store, fake, r, svc, TestClient(app)


def dev(d):
    return {"x-nuorb-device": d}


class NurEigene(unittest.TestCase):
    def setUp(self):
        self.store, self.fake, self.r, self.svc, self.c = neu()
        c = self.c
        self.ta = c.post("/internal/tasks", json={"title": "von A", "prompt": "p"}, headers=dev(A)).json()["task"]["id"]
        self.tb = c.post("/internal/tasks", json={"title": "von B", "prompt": "p"}, headers=dev(B)).json()["task"]["id"]
        self.tadm = c.post("/api/tasks", json={"title": "Admin", "prompt": "p", "kind": "general"}).json()["task"]["id"]

    def test_liste(self):
        ids = lambda r: sorted(t["id"] for t in r.json()["tasks"])
        self.assertEqual(ids(self.c.get("/internal/tasks", headers=dev(A))), [self.ta])
        self.assertEqual(ids(self.c.get("/internal/tasks", headers=dev(B))), [self.tb])
        self.assertEqual(ids(self.c.get("/api/tasks")), sorted([self.ta, self.tb, self.tadm]), "Admin sieht alles")

    def test_fremd_wie_unbekannt(self):
        unbekannt = self.c.get("/internal/tasks/t_0000000000000000", headers=dev(A))
        for tid in (self.tb, self.tadm):
            r = self.c.get(f"/internal/tasks/{tid}", headers=dev(A))
            self.assertEqual((r.status_code, r.json()["code"]), (404, "task_not_found"))
            self.assertEqual(r.json()["code"], unbekannt.json()["code"])
            for action, body in (("cancel", {}), ("pause", {}), ("resume", {}), ("quarantine", {"confirm": True}),
                                 ("approval", {"decision": "deny", "request_id": "x"})):
                r = self.c.post(f"/internal/tasks/{tid}/{action}", json=body, headers=dev(A))
                self.assertEqual(r.status_code, 404, (tid, action))
        self.assertEqual(self.store.get(self.tb)["state"], "queued", "nichts geändert")
        self.assertEqual(self.c.get(f"/internal/tasks/{self.ta}", headers=dev(A)).status_code, 200)
        self.assertEqual(self.c.post(f"/internal/tasks/{self.ta}/pause", json={}, headers=dev(A)).status_code, 200)

    def test_gesperrte_eigene_aufgabe_fuer_geraet_404(self):
        (self.store.root / self.ta / "state.json").write_text("{}")
        self.assertEqual(self.c.get(f"/internal/tasks/{self.ta}", headers=dev(A)).status_code, 404)
        self.assertEqual(self.c.get(f"/api/tasks/{self.ta}").status_code, 423, "Admin sieht die Sperre")
        self.assertEqual([t["id"] for t in self.c.get("/internal/tasks", headers=dev(A)).json()["tasks"]], [])

    def test_admin_steuert_auch_geraeteaufgaben(self):
        self.assertEqual(self.c.post(f"/api/tasks/{self.tb}/cancel", json={}).json()["task"]["state"], "cancelled")


class RechtCoding(unittest.TestCase):
    def test_projekt_aufgabe_und_freigabe(self):
        store, fake, r, svc, c = neu([[{"event": "approval.request", "prompt_id": "q1", "execution_generation": 1,
                                        "command": "rm x"}]] * 3)
        body = {"title": "t", "prompt": "p", "project": PID}
        r1 = c.post("/internal/tasks", json=body, headers=dev(A))
        self.assertEqual((r1.status_code, r1.json()["code"]), (403, "forbidden"))
        self.assertEqual(c.post("/internal/tasks", json=body, headers=dev(C)).status_code, 200)
        self.assertEqual(c.post("/api/tasks", json=body).status_code, 200)

    def test_freigabe_nur_mit_recht(self):
        for d, erwartet in ((A, 403), (C, 200)):
            store, fake, r, svc, c = neu([[{"event": "approval.request", "prompt_id": "q1", "execution_generation": 1,
                                            "command": "rm x"}]])
            tid = c.post("/internal/tasks", json={"title": "a", "prompt": "p", "kind": "general"}, headers=dev(d)).json()["task"]["id"]
            r.step()
            r.join_pumps()
            self.assertEqual(store.get(tid)["state"], "waiting_for_approval")
            rr = c.post(f"/internal/tasks/{tid}/approval", json={"decision": "deny", "request_id": "q1"}, headers=dev(d))
            self.assertEqual(rr.status_code, erwartet, rr.text)
            self.assertEqual(len([x for x in fake.calls if x[0] == "approval"]), 0 if erwartet == 403 else 1)

    def test_projekte_fuer_geraete(self):
        _, _, _, svc, c = neu()
        self.assertEqual(c.get("/internal/projects", headers=dev(A)).json(), {"projects": [], "coding": False})
        self.assertEqual(c.get("/internal/projects", headers=dev(C)).json(),
                         {"projects": [{"id": PID, "name": "Web", "kind": "sandbox"}], "coding": True})
        self.assertEqual(c.get("/internal/projects", headers=dev("d_ffffffffffff")).status_code, 403)


class Geraeterecht(unittest.TestCase):
    def test_set_device_coding_nur_dieses_feld(self):
        d = T / "jc"
        d.mkdir()
        jc = lade("nuorb_common_access_test", APP / "nuorb_common.py",
                  {"HERMES_HOME": str(d / "hermes"), "NUORB_MODELS": str(d / "models")})
        jc.DEVICES.parent.mkdir(parents=True, exist_ok=True)
        jc.DEVICES.write_text(json.dumps({A: {"name": "Handy", "platform": "android", "token": "h", "ip": "x"}}))
        self.assertTrue(jc.set_device_coding(A, True))
        self.assertEqual(jc.devices()[A], {"name": "Handy", "platform": "android", "token": "h", "ip": "x", "coding": True})
        self.assertTrue(jc.set_device_coding(A, False))
        self.assertNotIn("coding", jc.devices()[A], "aus = Feld fehlt (Standard)")
        self.assertFalse(jc.set_device_coding(B, True))
        with self.assertRaises(ValueError):
            jc.set_device_coding(A, "ja")

    def test_panel_route_und_seite(self):
        src = (APP / "admin_main.py").read_text(encoding="utf-8")
        self.assertIn('APIRoute("/api/pairing/coding", pairing_coding, methods=["POST"])', src)
        self.assertIn('if on and d.get("confirm") is not True:', src)
        self.assertIn('"coding": v.get("coding") is True', src)
        js = (APP / "pages/koppeln.js").read_text(encoding="utf-8")
        self.assertIn("confirm(m.sureCoding(x.name))", js)
        self.assertIn('"/api/pairing/coding"', js)
        node = shutil.which("node")
        if node:
            self.assertEqual(subprocess.run([node, "--check", str(APP / "pages/koppeln.js")]).returncode, 0)


class Grenzen(unittest.TestCase):
    def test_offene_aufgaben_je_quelle(self):
        _, _, _, svc, c = neu(limits={"open_device": 2, "open_admin": 3})
        for i in range(2):
            self.assertEqual(c.post("/internal/tasks", json={"title": f"t{i}", "prompt": "p", "idempotency_key": f"k{i}"},
                                    headers=dev(A)).status_code, 200)
        r = c.post("/internal/tasks", json={"title": "zu viel", "prompt": "p"}, headers=dev(A))
        self.assertEqual((r.status_code, r.json()["code"]), (429, "too_many_tasks"))
        r = c.post("/internal/tasks", json={"title": "t0", "prompt": "p", "idempotency_key": "k0"}, headers=dev(A))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["replayed"], "Wiederholung zählt nicht")
        self.assertEqual(c.post("/internal/tasks", json={"title": "B", "prompt": "p"}, headers=dev(B)).status_code, 200,
                         "je Gerät")
        tid = c.get("/internal/tasks", headers=dev(A)).json()["tasks"][0]["id"]
        c.post(f"/internal/tasks/{tid}/cancel", json={}, headers=dev(A))
        self.assertEqual(c.post("/internal/tasks", json={"title": "wieder", "prompt": "p"}, headers=dev(A)).status_code, 200,
                         "beendete zählen nicht")
        for i in range(3):
            c.post("/api/tasks", json={"title": f"a{i}", "prompt": "p", "kind": "general"})
        self.assertEqual(c.post("/api/tasks", json={"title": "a", "prompt": "p", "kind": "general"}).status_code, 429)

    def test_rate_limit_pro_stunde(self):
        uhr = [10_000.0]
        store, _, _, svc, c = neu(limits={"open_device": 100, "create_per_hour_device": 3}, clock=lambda: uhr[0])
        store.clock = lambda: uhr[0]
        for i in range(3):
            tid = c.post("/internal/tasks", json={"title": f"t{i}", "prompt": "p"}, headers=dev(A)).json()["task"]["id"]
            c.post(f"/internal/tasks/{tid}/cancel", json={}, headers=dev(A))
        r = c.post("/internal/tasks", json={"title": "t", "prompt": "p"}, headers=dev(A))
        self.assertEqual((r.status_code, r.json()["code"]), (429, "rate_limited"))
        uhr[0] += 3601
        self.assertEqual(c.post("/internal/tasks", json={"title": "t", "prompt": "p"}, headers=dev(A)).status_code, 200)

    def test_grenzen_aus_tasks_json(self):
        d = T / "conf-lim"
        d.mkdir()
        (d / "tasks.json").write_text(json.dumps({"limits": {"open_device": 1, "create_per_hour_device": 2,
                                                             "open_admin": -1, "unbekannt": 3, "open_admin_x": True}}))
        lim = ta.load_config(d)["limits"]
        self.assertEqual((lim["open_device"], lim["create_per_hour_device"], lim["open_admin"]), (1, 2, 50))
        self.assertNotIn("unbekannt", lim)


class IndexStattVollpruefung(unittest.TestCase):
    def test_liste_ohne_prozess_lock_und_ohne_kettenpruefung(self):
        store, _, _, svc, _ = neu()
        tid = store.create("echt", "p").task["id"]
        frisch = nt.TaskStore(store.root)

        def kein_mutex():
            raise AssertionError("list() darf den Prozess-Lock nicht nehmen")
        frisch._mutex = kein_mutex
        e = frisch.list()
        self.assertEqual((e[0]["id"], e[0]["verified"], e[0]["title"]), (tid, False, "echt"))
        store.get(tid)
        self.assertTrue(store.list()[0]["verified"], "aus dem Cache: geprüft")

    def test_manipuliertes_abbild_faellt_beim_laden_auf(self):
        store, _, _, _, _ = neu()
        tid = store.create("echt", "p").task["id"]
        s = json.loads((store.root / tid / "state.json").read_text())
        s["task"]["title"] = "gefälscht"
        (store.root / tid / "state.json").write_text(json.dumps(s))
        frisch = nt.TaskStore(store.root)
        self.assertEqual(frisch.list()[0]["title"], "gefälscht")   # Index, ungeprüft
        self.assertFalse(frisch.list()[0]["verified"])
        with self.assertRaises(nt.TaskLocked):
            frisch.get(tid)
        self.assertTrue(frisch.list()[0]["locked"])

    def test_kaputtes_abbild_im_index(self):
        store, _, _, _, _ = neu()
        tid = store.create("echt", "p").task["id"]
        (store.root / tid / "state.json").write_text("kaputt")
        self.assertTrue(nt.TaskStore(store.root).list()[0]["locked"])


class Weiterleitung(unittest.TestCase):
    def test_nur_loopback(self):
        ok = ("https://127.0.0.1:8444", "https://[::1]:8444/", "https://127.0.0.1:19444")
        for u in ok:
            ut.check_admin_url(u)
        for u in ("https://localhost:8444", "https://192.168.1.50:8444", "https://127.0.0.2:8444", "https://127.0.0.1",
                  "http://127.0.0.1:8444", "https://127.0.0.1:8444/x", "https://u:p@127.0.0.1:8444",
                  "https://127.0.0.1:8444?x=1", "ftp://127.0.0.1:21", "https://127.0.0.1.example.org:8444"):
            with self.assertRaises(ValueError, msg=u):
                ut.check_admin_url(u)
        ut.check_admin_url("http://127.0.0.1:8444", allow_plain=True)
        with self.assertRaises(ValueError):
            ut.Forwarder("https://example.org:8444", T / "x", transport=httpx.MockTransport(lambda r: httpx.Response(200)))

    def _install(self, mode, url, cert=None, ca=None):
        class UI:
            ADMIN_URL, ADMIN_TOKEN_FILE, CERT_DIR = url, T / "tok", (ca or T)

        class JC:
            @staticmethod
            def tls_mode():
                return mode

            @staticmethod
            def cert_paths():
                return (cert or T / "fehlt.pem", T / "fehlt.key")
        app = FastAPI()
        app.router.routes.extend(ut.install(UI, JC, lambda r: A))
        return TestClient(app)

    def test_unsicher_eingerichtet_heisst_503(self):
        for mode, url in (("off", "https://127.0.0.1:8444"), ("selfsigned", "https://192.168.1.50:8444"),
                          ("custom", "https://127.0.0.1:8444"), ("selfsigned", "https://127.0.0.1:8444")):
            r = self._install(mode, url).get("/api/tasks")   # custom/selfsigned: Zertifikat bzw. CA fehlt hier
            self.assertEqual((r.status_code, r.json()["code"]), (503, "forward_not_secure"), (mode, url))

    @unittest.skipUnless(shutil.which("openssl"), "openssl fehlt")
    def test_tls_kontexte(self):
        d = T / "pki"
        d.mkdir()
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                        "-keyout", str(d / "k.pem"), "-out", str(d / "c.pem"), "-days", "2", "-subj", "/CN=nuorb.test",
                        "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
        (d / "full.pem").write_text((d / "c.pem").read_text() + (d / "c.pem").read_text())
        ctx = ut.tls_context("custom", cert_file=d / "full.pem")
        self.assertFalse(ctx.check_hostname)
        self.assertTrue(ctx.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(len(ctx.get_ca_certs()), 1, "nur das Blatt als Anker")
        (d / "nuorb-ca.crt").write_text((d / "c.pem").read_text())
        ctx2 = ut.tls_context("selfsigned", ca_file=d / "nuorb-ca.crt")
        self.assertTrue(ctx2.check_hostname)
        self.assertIsNone(ut.tls_context("off"))
        c = self._install("custom", "https://127.0.0.1:8444", cert=d / "full.pem")
        self.assertEqual(c.get("/api/tasks").json()["code"], "admin_not_ready", "eingerichtet; hier fehlt nur das Token")
        c = self._install("off", "http://127.0.0.1:8444")
        self.assertEqual(c.get("/api/tasks").json()["code"], "admin_not_ready")

    def test_projekte_ueber_oberflaeche(self):
        seen = []
        tok = T / "ui.token"
        tok.write_text("t" * 20)

        def panel(req):
            seen.append(req)
            return httpx.Response(200, json={"projects": [], "coding": False})
        app = FastAPI()
        app.router.routes.extend(ut.routes(ut.Forwarder("https://127.0.0.1:8444", tok,
                                                        transport=httpx.MockTransport(panel)), lambda r: A))
        c = TestClient(app)
        self.assertEqual(c.get("/api/projects").json(), {"projects": [], "coding": False})
        self.assertEqual(str(seen[0].url), "https://127.0.0.1:8444/internal/projects")
        self.assertEqual(seen[0].headers["x-nuorb-device"], A)
        app2 = FastAPI()
        app2.router.routes.extend(ut.routes(ut.Forwarder("https://127.0.0.1:8444", tok,
                                                         transport=httpx.MockTransport(panel)), lambda r: None))
        self.assertEqual(TestClient(app2).get("/api/projects").status_code, 403)


if __name__ == "__main__":
    unittest.main()
