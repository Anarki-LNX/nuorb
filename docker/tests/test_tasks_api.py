"""PK5-Folge: Runner (genau einer, flock auf tasks/runner.lock) und Routen /api/tasks, /internal/tasks (tasks_api.py).
Kein Netz: FakeTransport. Die Routen laufen lokal an einer kleinen FastAPI-App; die Einbindung ins echte Panel prüft
PanelEinbindung (braucht die Abhängigkeiten des Images, sonst übersprungen)."""
from __future__ import annotations

import json
import os
import sys
import unittest

from _lade import APP, SRC, lade, temp_ordner

T = temp_ordner("tasks-api")
sys.path.insert(0, str(APP))
nt = lade("nuorb_tasks", APP / "nuorb_tasks.py", {})          # tasks_api importiert nuorb_tasks unter diesem Namen
ta = lade("tasks_api_test", APP / "tasks_api.py", {})
_n = [0]
DEV = "d_0123456789ab"


def neu(scripts=None, **kw):
    _n[0] += 1
    d = T / f"r{_n[0]}"
    d.mkdir()
    store = nt.TaskStore(d / "tasks")
    fake = nt.FakeTransport(scripts)
    return store, fake, ta.TaskRunner(store, fake, interval=0.05, **kw)


def lauf(runner, n=3):
    for _ in range(n):
        runner.step()
        runner.join_pumps()


class RunnerLock(unittest.TestCase):
    def test_zweiter_runner_bekommt_keinen_lock(self):
        store, fake, r1 = neu()
        r2 = ta.TaskRunner(store, fake)
        r3 = ta.TaskRunner(nt.TaskStore(store.root), fake)    # wie ein zweiter Prozess: eigener Store, eigene fd
        self.assertTrue(r1.acquire())
        self.assertFalse(r2.acquire())
        self.assertFalse(r3.start(thread=False))
        self.assertFalse(r3.owner)
        store.create("t", "p")
        r3.step()                                              # liest nur: startet nichts
        self.assertEqual(fake.calls, [])
        r1.release()
        self.assertTrue(r2.acquire())
        self.assertFalse(r1.acquire())
        r2.release()
        self.assertEqual(os.stat(store.root / "runner.lock").st_mode & 0o777, 0o600)

    def test_symlink_als_lockdatei(self):
        store, fake, r = neu()
        ziel = T / f"lock-ziel-{_n[0]}"
        ziel.write_text("")
        os.symlink(ziel, store.root / "runner.lock")
        with self.assertRaises(OSError):
            r.acquire()
        self.assertFalse(r.owner)

    def test_thread_startet_und_endet(self):
        store, fake, r = neu([[{"event": "run.completed"}]])
        tid = store.create("t", "p").task["id"]
        self.assertTrue(r.start())
        try:
            for _ in range(200):
                if store.get(tid)["state"] == "completed":
                    break
                r.wake()
                import time
                time.sleep(0.02)
        finally:
            r.shutdown()
        self.assertEqual(store.get(tid)["state"], "completed")
        self.assertFalse(r.owner)


class RunnerLauf(unittest.TestCase):
    def test_wartende_aufgabe_wird_gestartet_und_abgearbeitet(self):
        store, fake, r = neu([[{"event": "message.started"}, {"event": "run.completed"}]])
        self.assertTrue(r.start(thread=False))
        tid = store.create("t", "p").task["id"]
        lauf(r)
        t = store.get(tid)
        self.assertEqual((t["state"], t["run_id"], t["run_active"]), ("completed", "run_1", False))
        self.assertEqual([c[0] for c in fake.calls].count("start"), 1)
        self.assertEqual(store.events(tid)[-1]["type"], "transition")

    def test_hoechstens_max_parallel(self):
        offen = [{"event": "tool.started", "tool": "x", "tool_call_id": "c"}]    # Strom endet, Run läuft weiter
        store, fake, r = neu([offen, offen], max_parallel=1)
        r.start(thread=False)
        a = store.create("a", "p").task["id"]
        b = store.create("b", "p").task["id"]
        lauf(r)
        self.assertEqual(store.get(a)["state"], "running")
        self.assertEqual(store.get(b)["state"], "queued")
        self.assertEqual([c[0] for c in fake.calls].count("start"), 1)

    def test_neuverbinden_ohne_doppelte_ereignisse(self):
        store, fake, r = neu([[{"event": "tool.started", "tool": "x", "tool_call_id": "c1"}]])
        r.start(thread=False)
        tid = store.create("t", "p").task["id"]
        lauf(r, 1)
        fake.runs["run_1"]["events"] += [{"event": "tool.completed", "tool": "x", "tool_call_id": "c1"},
                                         {"event": "run.completed"}]
        lauf(r, 2)
        t = store.get(tid)
        self.assertEqual((t["state"], t["usage"]["tool_calls"]), ("completed", 1))
        self.assertIn(("events", "run_1", 0), fake.calls)    # zweiter Abruf ab seq 0 (Last-Event-ID)

    def test_stoppt_run_nach_abbruch_aus_anderem_prozess(self):
        store, fake, r = neu([[{"event": "tool.started", "tool": "x", "tool_call_id": "c"}]])
        r.start(thread=False)
        tid = store.create("t", "p").task["id"]
        lauf(r, 1)
        lesend = ta.TasksService(nt.TaskStore(store.root), ta.TaskRunner(nt.TaskStore(store.root), fake))
        lesend.command("admin", tid, "cancel", {})            # nur gespeichert, kein Transport
        self.assertNotIn(("stop", "run_1"), fake.calls)
        lauf(r, 1)
        self.assertIn(("stop", "run_1"), fake.calls)
        self.assertEqual((store.get(tid)["state"], nt.cancelling(store.get(tid))), ("paused", True), "der Run läuft noch")
        fake.runs["run_1"]["events"].append({"event": "run.cancelled"})
        lauf(r, 1)
        self.assertEqual((store.get(tid)["state"], store.get(tid)["run_active"]), ("cancelled", False))

    def test_start_wiederanlauf_und_reconcile(self):
        store, fake, r = neu()
        tid = store.create("t", "p").task["id"]
        store.transition(tid, "running", "x")                 # „Absturz“ mitten im Lauf
        self.assertTrue(r.start(thread=False))
        t = store.get(tid)
        self.assertEqual((t["state"], t["reason"]), ("interrupted", "process_restart"))
        lauf(r)
        self.assertEqual(fake.calls, [], "unterbrochene Aufgaben startet der Runner nicht von selbst")

    def test_budget_tick_stoppt_run(self):
        store, fake, r = neu([[{"event": "tool.started", "tool": "x", "tool_call_id": "c"}]])
        r.start(thread=False)
        uhr = [1000.0]
        store.clock = lambda: uhr[0]
        tid = store.create("t", "p", budget={"max_runtime_s": 5}).task["id"]
        lauf(r, 1)
        uhr[0] += 10
        lauf(r, 1)
        t = store.get(tid)
        self.assertEqual((t["state"], t["reason"]), ("paused", "budget_runtime"))
        self.assertIn(("stop", "run_1"), fake.calls)


class Dienst(unittest.TestCase):
    def setUp(self):
        self.store, self.fake, self.r = neu([[{"event": "approval.request", "prompt_id": "p1",
                                               "execution_generation": 1, "command": "rm x"}]])
        self.r.start(thread=False)
        self.audit = []
        self.svc = ta.TasksService(self.store, self.r, audit=lambda w, x: self.audit.append((w, x)),
                                   device_known=lambda d: d == DEV)

    def test_quelle_und_erzeugter_schluessel(self):
        res = self.svc.create("admin", {"title": "T", "prompt": "P", "kind": "general"})
        self.assertEqual(res["task"]["created_by"], "admin")
        src = self.svc.source_for_device(DEV)
        with self.assertRaises(nt.TaskNotFound):            # fremde Aufgabe (des Admins): für das Gerät nicht da
            self.svc.command(src, res["task"]["id"], "pause", {})
        res = self.svc.create(src, {"title": "T", "prompt": "P"})
        tid = res["task"]["id"]
        self.svc.command(src, tid, "pause", {})
        cmds = self.store.get(tid)["commands"]
        self.assertEqual([(c["cmd"], c["source"]) for c in cmds.values()], [("pause", f"device:{DEV}")])
        self.assertTrue(next(iter(cmds)).startswith("srv-"))
        self.assertIn((src, f"Aufgabe angelegt: {tid} T"), self.audit)

    def test_freigabe_mit_bindungsfeld(self):
        tid = self.svc.create("admin", {"title": "T", "prompt": "P", "kind": "general"})["task"]["id"]
        lauf(self.r, 1)
        self.assertEqual(self.store.get(tid)["state"], "waiting_for_approval")
        with self.assertRaises(nt.TaskError):
            self.svc.command("admin", tid, "approval", {"choice": "always"})
        self.svc.command("admin", tid, "approval", {"decision": "deny", "idempotency_key": "f-1", "request_id": "p1"})
        c = self.store.get(tid)["commands"]["f-1"]
        self.assertEqual((c["cmd"], c["source"], c["binding"]), ("approval", "admin", None))
        self.assertEqual([x for x in self.fake.calls if x[0] == "approval"][0][2]["choice"], "deny")

    def test_freigabe_ohne_runner_abgelehnt(self):
        svc = ta.TasksService(self.store, ta.TaskRunner(nt.TaskStore(self.store.root), self.fake))
        tid = self.svc.create("admin", {"title": "T", "prompt": "P", "kind": "general"})["task"]["id"]
        lauf(self.r, 1)
        with self.assertRaises(ta.NotOwner):
            svc.command("admin", tid, "approval", {"choice": "once"})

    def test_unbekanntes_geraet(self):
        for d in ("d_ffffffffffff", "../x", "", None, "admin"):
            with self.assertRaises(PermissionError):
                self.svc.source_for_device(d)

    def test_quarantaene(self):
        tid = self.svc.create("admin", {"title": "T", "prompt": "P", "key": "q-1", "kind": "general"})["task"]["id"]
        with self.assertRaises(nt.InvalidTransition):
            self.svc.command("admin", tid, "quarantine", {"confirm": True})   # nicht gesperrt
        (self.store.root / tid / "state.json").write_text("{}")
        with self.assertRaises(nt.TaskLocked):
            self.store.get(tid)
        with self.assertRaises(nt.TaskNotFound):            # Gerät: gesperrte (Besitzer nicht prüfbar) = 404
            self.svc.command(f"device:{DEV}", tid, "quarantine", {"confirm": True})
        with self.assertRaises(nt.NeedsDecision):
            self.svc.command("admin", tid, "quarantine", {})
        res = self.svc.command("admin", tid, "quarantine", {"confirm": True})
        q = self.store.root / res["moved_to"]
        self.assertTrue((q / "events.jsonl").is_file(), "verschoben, nicht gelöscht")
        self.assertFalse((self.store.root / tid).exists())
        self.assertEqual(len(list((self.store.root / "quarantine").glob("*.json"))), 1, "Index mit verschoben")
        self.assertNotIn(tid, [t["id"] for t in self.store.list()])
        neu_tid = self.svc.create("admin", {"title": "T", "prompt": "P", "key": "q-1", "kind": "general"})["task"]["id"]
        self.assertNotEqual(neu_tid, tid)

    def test_eingaben(self):
        for b in ({"prompt": "p"}, {"title": "", "prompt": "p"}, {"title": "t"}, {"title": "t" * 201, "prompt": "p"},
                  {"title": "t", "prompt": "p", "budget": [1]}, {"title": "t", "prompt": "p", "key": 5}):
            with self.assertRaises(nt.TaskError, msg=b):
                self.svc.create("admin", b)


class CodingBereich(unittest.TestCase):
    """Felder für den Coding-Bereich: Projekt je Aufgabe (Filter), Budget-Vorschlag, Werkzeug und Argumente in der
    Freigabe, Diff aus dem Ereignisprotokoll."""
    P1, P2 = "p_00000000000000a1", "p_00000000000000a2"

    def setUp(self):
        self.store, self.fake, self.r = neu([[{"event": "tool.started", "tool": "terminal", "tool_call_id": "c1",
                                               "preview": "rm -r build"},
                                              {"event": "approval.request", "prompt_id": "p1", "execution_generation": 2,
                                               "command": "rm -r build", "pattern_key": "rm_recursive"}]])
        self.r.start(thread=False)
        self.svc = ta.TasksService(self.store, self.r, project_known=lambda p: p in (self.P1, self.P2))

    def test_projekt_und_filter(self):
        a = self.svc.create("admin", {"title": "A", "prompt": "p", "project": self.P1})["task"]["id"]
        self.svc.create("admin", {"title": "B", "prompt": "p", "project": self.P2})
        self.svc.create("admin", {"title": "C", "prompt": "p", "kind": "general"})
        self.assertEqual([t["id"] for t in self.svc.list(self.P1)["tasks"]], [a])
        self.assertEqual(len(self.svc.list()["tasks"]), 3)
        with self.assertRaises(nt.TaskNotFound):
            self.svc.create("admin", {"title": "X", "prompt": "p", "project": "p_ffffffffffffffff"})
        for bad in ("../x", "p_1", 5):
            with self.assertRaises(nt.TaskError):
                self.svc.create("admin", {"title": "X", "prompt": "p", "project": bad})
        with self.assertRaises(nt.TaskError):
            self.svc.list("../x")

    def test_budget_vorschlag_konfigurierbar(self):
        self.assertEqual(self.svc.list()["default_budget"]["max_tokens"], nt.DEFAULT_BUDGET["max_tokens"])
        store = nt.TaskStore(self.store.root, default_budget={"max_tokens": 5000})
        svc = ta.TasksService(store, None)
        self.assertEqual(svc.list()["default_budget"]["max_tokens"], 5000)
        self.assertEqual(svc.create("admin", {"title": "t", "prompt": "p", "kind": "general"})["task"]["budget"]["max_tokens"], 5000)

    def test_freigabekarte_mit_werkzeug_und_argumenten(self):
        tid = self.svc.create("admin", {"title": "t", "prompt": "p", "kind": "general"})["task"]["id"]
        lauf(self.r, 1)
        pa = self.store.get(tid)["pending_approval"]
        self.assertEqual((pa["tool"], pa["args"], pa["command"], pa["pattern_key"]),
                         ("terminal", "rm -r build", "rm -r build", "rm_recursive"))

    def test_diff(self):
        tid = self.svc.create("admin", {"title": "t", "prompt": "p", "kind": "general"})["task"]["id"]
        self.assertIsNone(self.svc.detail(tid)["task"]["diff"])
        self.store.record_diff(tid, "--- a/x\n+++ b/x\n" + "+\"zeile\"\n" * 20000, source="git")
        d = self.svc.detail(tid)
        self.assertTrue(d["task"]["diff"]["truncated"])
        self.assertEqual(d["task"]["diff"]["source"], "git")
        self.assertEqual(d["events"][-1]["type"], "diff")
        self.assertEqual(self.store.get(tid)["state"], "queued", "großer Diff pausiert die Aufgabe nicht")
        with self.assertRaises(nt.TaskError):
            self.store.record_diff(tid, None)


class FreigabeAbgleich(unittest.TestCase):
    """Antwort muss genau die offene Freigabe treffen (request_id Pflicht, execution_generation wenn mitgeschickt),
    sonst 409 approval_mismatch und nichts geht an Hermes. Feldnamen der App (decision, idempotency_key) und alte
    (choice, key) gelten beide; widersprechen sie sich im selben Körper: 400."""

    def setUp(self):
        from fastapi import FastAPI
        from starlette.testclient import TestClient
        self.store, self.fake, self.r = neu([[{"event": "tool.started", "tool": "terminal", "tool_call_id": "c1"},
                                              {"event": "approval.request", "prompt_id": "p7",
                                               "execution_generation": 4, "command": "rm -r x"}]])
        self.r.start(thread=False)
        self.svc = ta.TasksService(self.store, self.r, device_info=lambda d: {"coding": True} if d == DEV else None)
        self.tid = self.svc.create(f"device:{DEV}", {"title": "t", "prompt": "p", "kind": "general"})["task"]["id"]
        lauf(self.r, 1)
        self.assertEqual(self.store.get(self.tid)["state"], "waiting_for_approval")
        app = FastAPI()
        app.router.routes.extend(ta.build_routes(self.svc))
        self.c = TestClient(app)

    def sent(self):
        return [x for x in self.fake.calls if x[0] == "approval"]

    def post(self, body, dev=False):
        path = f"/{'internal' if dev else 'api'}/tasks/{self.tid}/approval"
        return self.c.post(path, json=body, headers={"x-nuorb-device": DEV} if dev else {})

    def test_fehlende_oder_falsche_request_id(self):
        for body in ({"decision": "once"}, {"decision": "once", "request_id": "p6"}, {"decision": "once", "request_id": 7},
                     {"decision": "once", "request_id": ""},
                     {"decision": "once", "request_id": "p7", "execution_generation": 3},
                     {"decision": "once", "request_id": "p7", "execution_generation": True}):
            for dev in (False, True):
                r = self.post(body, dev)
                self.assertEqual((r.status_code, r.json().get("code")), (409, "approval_mismatch"), (body, dev))
        self.assertEqual(self.sent(), [], "nichts an Hermes")
        self.assertEqual(self.store.get(self.tid)["state"], "waiting_for_approval")

    def test_richtig_und_wiederholung(self):
        body = {"decision": "deny", "request_id": "p7", "execution_generation": 4, "idempotency_key": "a-7"}
        r = self.post(body)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["replayed"])
        self.assertEqual(self.sent(), [("approval", "run_1", {"choice": "deny", "request_id": "p7", "execution_generation": 4})])
        r = self.post(body)
        self.assertTrue(r.json()["replayed"])
        for anders in ({**body, "request_id": "p8"}, {**body, "decision": "once"}):
            r = self.post(anders)
            self.assertEqual((r.status_code, r.json().get("code")), (409, "approval_mismatch"))
        self.assertEqual(len(self.sent()), 1)

    def test_alte_feldnamen_gelten_weiter(self):
        r = self.post({"choice": "deny", "request_id": "p7", "key": "alt-1"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("alt-1", self.store.get(self.tid)["commands"])
        self.assertEqual(self.sent()[0][2]["choice"], "deny")

    def test_widerspruch_400(self):
        for body in ({"decision": "once", "choice": "deny", "request_id": "p7"},
                     {"decision": "once", "request_id": "p7", "idempotency_key": "a", "key": "b"}):
            r = self.post(body)
            self.assertEqual(r.status_code, 400, body)
        self.assertEqual(self.post({"decision": "deny", "choice": "deny", "request_id": "p7",
                                    "idempotency_key": "g", "key": "g"}).status_code, 200, "gleiche Werte sind kein Widerspruch")
        r = self.c.post("/api/tasks", json={"title": "t", "prompt": "p", "idempotency_key": "x", "key": "y", "kind": "general"})
        self.assertEqual(r.status_code, 400)

    def test_idempotency_key_bei_anderen_befehlen(self):
        r = self.c.post("/api/tasks", json={"title": "t2", "prompt": "p", "idempotency_key": "neu-1", "kind": "general"})
        tid = r.json()["task"]["id"]
        self.assertTrue(self.c.post("/api/tasks", json={"title": "t2", "prompt": "p", "key": "neu-1", "kind": "general"}).json()["replayed"])
        self.c.post(f"/api/tasks/{tid}/pause", json={"idempotency_key": "pz-1"})
        self.assertIn("pz-1", self.store.get(tid)["commands"])


class Routen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi import FastAPI
        from starlette.testclient import TestClient
        cls.store, cls.fake, cls.r = neu([[{"event": "run.completed"}]])
        cls.r.start(thread=False)
        cls.svc = ta.TasksService(cls.store, cls.r, device_known=lambda d: d == DEV)
        app = FastAPI()
        app.router.routes.extend(ta.build_routes(cls.svc))
        cls.c = TestClient(app)

    def test_admin_ablauf(self):
        c = self.c
        r = c.post("/api/tasks", json={"title": "T", "prompt": "P", "key": "k-r1", "kind": "general"})
        self.assertEqual(r.status_code, 200, r.text)
        tid = r.json()["task"]["id"]
        self.assertTrue(c.post("/api/tasks", json={"title": "T", "prompt": "P", "key": "k-r1", "kind": "general"}).json()["replayed"])
        self.assertEqual(c.post("/api/tasks", json={"title": "X", "prompt": "P", "key": "k-r1", "kind": "general"}).status_code, 409)
        self.assertIn(tid, [t["id"] for t in c.get("/api/tasks").json()["tasks"]])
        d = c.get(f"/api/tasks/{tid}?limit=5").json()
        self.assertEqual((d["task"]["state"], d["events"][0]["type"]), ("queued", "task.created"))
        self.assertEqual(c.post(f"/api/tasks/{tid}/pause", json={}).json()["task"]["state"], "paused")
        self.assertEqual(c.post(f"/api/tasks/{tid}/pause", json={}).status_code, 409)
        self.assertEqual(c.post(f"/api/tasks/{tid}/resume", json={}).json()["task"]["state"], "queued")
        self.assertEqual(c.post(f"/api/tasks/{tid}/cancel", json={}).json()["task"]["state"], "cancelled")
        self.assertEqual(c.post(f"/api/tasks/{tid}/approval", json={"choice": "once"}).status_code, 409)
        self.assertEqual(c.post(f"/api/tasks/{tid}/sprengen", json={}).status_code, 404)
        self.assertEqual(c.get("/api/tasks/t_0000000000000000").status_code, 404)
        self.assertEqual(c.get("/api/tasks/nicht-gueltig").status_code, 404)
        self.assertEqual(c.post("/api/tasks", content=b"[]", headers={"content-type": "application/json"}).status_code, 400)

    def test_gesperrt_423_und_quarantaene(self):
        c = self.c
        tid = c.post("/api/tasks", json={"title": "T", "prompt": "P", "kind": "general"}).json()["task"]["id"]
        (self.store.root / tid / "events.jsonl").write_text("kaputt\n")
        self.assertEqual(c.get(f"/api/tasks/{tid}").status_code, 423)
        self.assertEqual(c.post(f"/api/tasks/{tid}/cancel", json={}).status_code, 423)
        self.assertEqual(c.post(f"/internal/tasks/{tid}/quarantine", json={"confirm": True},
                                headers={"x-nuorb-device": DEV}).status_code, 404)
        self.assertEqual(c.post(f"/api/tasks/{tid}/quarantine", json={}).status_code, 409)
        self.assertEqual(c.post(f"/api/tasks/{tid}/quarantine", json={"confirm": True}).status_code, 200)

    def test_geraet(self):
        c = self.c
        self.assertEqual(c.get("/internal/tasks").status_code, 403)
        self.assertEqual(c.get("/internal/tasks", headers={"x-nuorb-device": "d_ffffffffffff"}).status_code, 403)
        h = {"x-nuorb-device": DEV}
        r = c.post("/internal/tasks", json={"title": "Vom Handy", "prompt": "P"}, headers=h)
        self.assertEqual(r.status_code, 200, r.text)
        tid = r.json()["task"]["id"]
        self.assertEqual(r.json()["task"]["created_by"], f"device:{DEV}")
        self.assertEqual(c.get(f"/internal/tasks/{tid}", headers=h).status_code, 200)
        self.assertEqual(c.post(f"/internal/tasks/{tid}/cancel", json={}, headers=h).json()["task"]["state"], "cancelled")

    def test_speicher_nicht_verfuegbar(self):
        from fastapi import FastAPI
        from starlette.testclient import TestClient

        def kaputt():
            raise OSError("weg")
        app = FastAPI()
        app.router.routes.extend(ta.build_routes(kaputt))
        self.assertEqual(TestClient(app).get("/api/tasks").status_code, 503)


class PanelEinbindung(unittest.TestCase):
    """Wie PanelLaufzeit in test_admin.py: admin_main mit eigenem server-Modul laden (im Image)."""

    def test_routen_im_panel(self):
        d = temp_ordner("tasks-panel")
        env = {"NUORB_HOME": str(d), "ADMIN_DATA": str(d / "data"), "HERMES_HOME": str(d / "hermes"),
               "HERMES_BIN": str(d / "fehlt/hermes"), "NUORB_UI_SETTINGS": str(d / "ui.json"),
               "ADMIN_CTL_DIR": str(d / "ctl"), "ADMIN_CERTS": str(d / "certs"), "NUORB_UI_STATIC": str(d / "static")}
        os.environ.pop("NUORB_HFS_SOCKET", None)
        try:
            lade("server", SRC / "admin/server.py", env)
            am = lade("nuorb_admin_main_tasks", APP / "admin_main.py", env)
        except ImportError as exc:
            self.skipTest(f"Abhängigkeit fehlt lokal: {exc}")
        finally:
            sys.modules.pop("server", None)
        pfade = {(getattr(r, "path", None), m) for r in am.app.routes for m in (getattr(r, "methods", None) or ())}
        for p, m in (("/api/tasks", "GET"), ("/api/tasks", "POST"), ("/api/tasks/{tid}/{action}", "POST"),
                     ("/internal/tasks", "POST"), ("/internal/projects", "GET"), ("/api/pairing/coding", "POST")):
            self.assertIn((p, m), pfade)
        self.assertIn("coding", am.PARTS)
        svc = am.tasks_api.SERVICE
        self.assertIsNone(svc, "ohne __main__ kein Runner und kein Speicher beim Import")
        self.assertIsNone(json.loads("null"))


class FakePolicy:
    """Wie der Freigabe-Socket des Policy-Dienstes (pending/grant/revoke), ohne Socket."""

    def __init__(self, pending=None, fail=None):
        self.items, self.fail = pending or [], fail
        self.calls = []

    def pending(self, rule_key):
        self.calls.append(("pending", rule_key))
        if self.fail == "pending":
            raise OSError("weg")
        return [dict(x) for x in self.items if x["rule_key"] == rule_key]

    def grant(self, **kw):
        self.calls.append(("grant", kw))
        if self.fail == "grant":
            raise ValueError("no matching pending call")
        return {"id": "g_" + "a" * 24, "expires": 2e9, **{k: kw[k] for k in ("session", "tool", "task")}}

    def revoke(self, gid):
        self.calls.append(("revoke", gid))
        return True


class FreigabePK7(unittest.TestCase):
    """once: ausstehenden Aufruf zur Karte lesen, Karten-Freigabe mit genau diesen Argumenten, dann Hermes „once“;
    deny und Abbruch ziehen zurück; nicht zuordenbar → 409, Hermes bekommt nichts."""

    RK = "nuorb:memory:" + "ab" * 8 + ":123456789"
    ARGS = {"action": "add", "content": "geheim-123"}
    ITEM = {"session": "nuorb-task-x", "tool": "memory", "args": ARGS, "args_too_large": False,
            "args_sha256": "ab" * 8 + "c" * 48, "rule_key": RK, "t": 1.0}

    def aufbau(self, pk="plugin_rule:" + RK, items=None, fail=None):
        self.store, self.fake, self.r = neu([[{"event": "approval.request", "prompt_id": "p1", "execution_generation": 2,
                                               "command": "<memory> (plugin approval rule)", "pattern_key": pk}]])
        self.r.start(thread=False)
        self.pol = FakePolicy([self.ITEM] if items is None else items, fail)
        self.svc = ta.TasksService(self.store, self.r, device_info=lambda d: {"coding": True} if d == DEV else None, policy=self.pol)
        self.tid = self.svc.create(f"device:{DEV}", {"title": "T", "prompt": "P", "kind": "general"})["task"]["id"]
        lauf(self.r, 1)
        self.assertEqual(self.store.get(self.tid)["state"], "waiting_for_approval")

    def hermes(self):
        return [x[2] for x in self.fake.calls if x[0] == "approval"]

    def test_once_mit_genau_diesen_argumenten(self):
        self.aufbau()
        src = self.svc.source_for_device(DEV)
        self.svc.command(src, self.tid, "approval", {"request_id": "p1", "choice": "once", "key": "o-1"})
        (g,) = [c[1] for c in self.pol.calls if c[0] == "grant"]
        self.assertEqual(g, {"session": "nuorb-task-x", "task": self.tid, "tool": "memory", "args": self.ARGS,
                             "by_kind": "device", "by_id": DEV, "rule_key": self.RK})
        self.assertEqual([c[0] for c in self.pol.calls], ["pending", "grant"])     # Reihenfolge: erst Freigabe
        self.assertEqual(self.hermes(), [{"request_id": "p1", "choice": "once", "execution_generation": 2}])
        b = self.store.get(self.tid)["commands"]["o-1"]["binding"]
        self.assertEqual((b["grant_id"], b["rule_key"], b["by"]), ("g_" + "a" * 24, self.RK, {"kind": "device", "id": DEV}))
        self.assertNotIn("geheim-123", json.dumps(self.store.get(self.tid)))      # keine Argumente im Aufgabenspeicher
        self.assertNotIn("geheim-123", (self.store.root / self.tid / "events.jsonl").read_text())
        # Wiederholung mit gleichem Schlüssel: keine zweite Freigabe, nichts Neues an Hermes
        self.svc.command(src, self.tid, "approval", {"request_id": "p1", "choice": "once", "key": "o-1"})
        self.assertEqual(len([c for c in self.pol.calls if c[0] == "grant"]), 1)

    def test_abgleich_vor_bindung(self):
        """approval_mismatch vor approval_unbound: falsche oder fehlende request_id fragt weder Policy noch Hermes."""
        for pk in ("plugin_rule:" + self.RK, "rm_recursive"):   # Karte bzw. Hermes' eigene Prüfung
            self.aufbau(pk=pk)
            for body in ({"decision": "once"}, {"decision": "once", "request_id": "p0"},
                         {"decision": "once", "request_id": "p1", "execution_generation": 9}):
                with self.assertRaises(nt.ApprovalMismatch, msg=(pk, body)):
                    self.svc.command("admin", self.tid, "approval", body)
            self.assertEqual(self.pol.calls, [])
            self.assertEqual(self.hermes(), [])
        with self.assertRaises(ta.ApprovalUnbound):   # erst mit passender request_id greift die Bindung
            self.svc.command("admin", self.tid, "approval", {"decision": "once", "request_id": "p1"})

    def test_admin_als_erteiler(self):
        self.aufbau()
        self.svc.command("admin", self.tid, "approval", {"request_id": "p1", "choice": "once"})
        (g,) = [c[1] for c in self.pol.calls if c[0] == "grant"]
        self.assertEqual((g["by_kind"], g["by_id"]), ("admin", "admin"))

    def test_deny_zieht_zurueck(self):
        self.aufbau()
        self.svc.command("admin", self.tid, "approval", {"request_id": "p1", "choice": "deny"})
        self.assertEqual(self.hermes()[0]["choice"], "deny")
        self.assertFalse([c for c in self.pol.calls if c[0] == "grant"])

    def test_deny_nach_once_ohne_zustellung_zieht_freigabe_zurueck(self):
        self.aufbau()
        orig = self.fake.approval

        def kaputt(run_id, body):
            if body["choice"] == "once":
                raise nt.TransportError("weg")
            return orig(run_id, body)
        self.fake.approval = kaputt
        self.svc.command("admin", self.tid, "approval", {"request_id": "p1", "choice": "once"})     # nicht zugestellt, bleibt wartend
        self.assertEqual(self.store.get(self.tid)["state"], "waiting_for_approval")
        self.svc.command("admin", self.tid, "approval", {"request_id": "p1", "choice": "deny"})
        self.assertIn(("revoke", "g_" + "a" * 24), self.pol.calls)

    def test_abbruch_zieht_zurueck(self):
        self.aufbau()
        orig = self.fake.approval
        self.fake.approval = lambda run_id, body: (_ for _ in ()).throw(nt.TransportError("weg"))
        self.svc.command("admin", self.tid, "approval", {"request_id": "p1", "choice": "once"})
        self.fake.approval = orig
        self.svc.command("admin", self.tid, "cancel", {})
        self.assertIn(("revoke", "g_" + "a" * 24), self.pol.calls)

    def nicht_frei(self, **kw):
        self.aufbau(**kw)
        with self.assertRaises(ta.ApprovalUnbound):
            self.svc.command("admin", self.tid, "approval", {"request_id": "p1", "choice": "once"})
        self.assertEqual(self.hermes(), [], "Hermes bekommt nichts")
        if kw.get("fail") != "grant":
            self.assertFalse([c for c in self.pol.calls if c[0] == "grant"])

    def test_hermes_eigene_pruefung_409(self):
        self.nicht_frei(pk="dangerous_command:rm")
        self.nicht_frei(pk=None)

    def test_kein_ausstehender_aufruf_409(self):
        self.nicht_frei(items=[])

    def test_mehrdeutig_409(self):
        self.nicht_frei(items=[self.ITEM, dict(self.ITEM)])

    def test_passt_nicht_409(self):
        self.nicht_frei(items=[{**self.ITEM, "tool": "skill_manage"}])
        self.nicht_frei(items=[{**self.ITEM, "args": None, "args_too_large": True}])
        self.nicht_frei(items=[{**self.ITEM, "args_sha256": "ff" * 32}])

    def test_policy_lehnt_ab_409(self):
        self.nicht_frei(fail="grant")

    def test_geraeteliste_nicht_verwendbar_ist_503(self):
        """Bündel B4: verloren, gesperrt, unsicher oder kaputt heißt nie „nicht gekoppelt“."""
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d:
            f, lock = Path(d) / "devices.json", Path(d) / "devices.json.lock"
            info = ta._device_info(SimpleNamespace(DEVICES_FILE=f))
            self.assertIsNone(info("d_0123456789ab"))              # Ersteinrichtung
            gut = json.dumps({"d_0123456789ab": {"name": "Handy", "platform": "android", "token": "a" * 64, "coding": True}})
            lock.touch(0o600)
            for name, text, modus, sperre in (("verloren", None, 0, 0o600), ("gesperrt", gut, 0o600, 0o400),
                                              ("schreibbar", gut, 0o666, 0o600), ("kaputt", "{", 0o600, 0o600)):
                with self.subTest(name):
                    f.unlink(missing_ok=True)
                    if text is not None:
                        f.write_text(text)
                        f.chmod(modus)
                    lock.chmod(sperre)
                    with self.assertRaises(ta.Unavailable) as c:
                        info("d_0123456789ab")
                    r = ta._error(c.exception)
                    self.assertEqual((r.status_code, json.loads(r.body)["code"]), (503, "device_store_unavailable"))
            f.write_text(gut)
            f.chmod(0o600)
            self.assertEqual(info("d_0123456789ab"), {"name": "Handy", "platform": "android", "coding": True})

    def test_policy_weg_503(self):
        self.aufbau(fail="pending")
        with self.assertRaises(ta.Unavailable):
            self.svc.command("admin", self.tid, "approval", {"request_id": "p1", "choice": "once"})
        self.assertEqual(self.hermes(), [])

    def test_route_409(self):
        from fastapi import FastAPI
        from starlette.testclient import TestClient
        self.aufbau(items=[])
        app = FastAPI()
        app.router.routes.extend(ta.build_routes(self.svc))
        r = TestClient(app).post(f"/api/tasks/{self.tid}/approval", json={"request_id": "p1", "choice": "once"})
        self.assertEqual((r.status_code, r.json()["code"]), (409, "approval_unbound"))


class FreigabeVorschau(unittest.TestCase):
    """Merge PK7/M20: approval.pending hält nur eine gekürzte, geschwärzte Vorschau (Anzeige), nie volle Argumente."""

    def test_vorschau_geschwaerzt_und_gekuerzt(self):
        store, fake, r = neu([[{"event": "tool.started", "tool": "terminal", "tool_call_id": "c1",
                                "preview": "curl -H 'Authorization: Bearer abc.def' api_key=SEHRGEHEIM sk-proj-0123456789 "
                                           + "x" * 500},
                               {"event": "approval.request", "prompt_id": "p1", "pattern_key": "plugin_rule:nuorb:t:-:1"}]])
        r.start(thread=False)
        svc = ta.TasksService(store, r)
        tid = svc.create("admin", {"title": "T", "prompt": "P", "kind": "general"})["task"]["id"]
        lauf(r, 1)
        pa = store.get(tid)["pending_approval"]
        self.assertEqual(pa["tool"], "terminal")
        for geheim in ("abc.def", "SEHRGEHEIM", "sk-proj-0123456789"):
            self.assertNotIn(geheim, pa["args"])
        self.assertLessEqual(len(pa["args"]), nt.PREVIEW_MAX)
        self.assertEqual(nt._preview(None), None)
        self.assertEqual(nt._preview({"password": "x1"}), '{"password": ***}')


if __name__ == "__main__":
    unittest.main()
