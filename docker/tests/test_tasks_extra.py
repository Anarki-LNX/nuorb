"""Masterauftrag Abschnitt 19 (Rest): Steer, Rückfrage (Hermes clarify), Abzweigen (fork), Sitzungsliste, Archiv mit
Aufbewahrungsfrist (nie automatisch löschen), Rotation des Ereignisprotokolls in komprimierte, hash-verkettete
Segmente (Kette prüfbar). Rechte wie Review P2. Kein Netz: FakeTransport."""
from __future__ import annotations

import json
import os
import sys
import unittest

import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient

from _lade import APP, lade, temp_ordner

T = temp_ordner("tasks-extra")
sys.path.insert(0, str(APP))
nt = lade("nuorb_tasks", APP / "nuorb_tasks.py", {})
ta = lade("tasks_api", APP / "tasks_api.py", {})
ut = lade("ui_tasks_extra_test", APP / "ui_tasks.py", {})
A, C = "d_aaaaaaaaaaaa", "d_cccccccccccc"          # A ohne Recht, C mit „coding“
DEVICES = {A: {"coding": False}, C: {"coding": True}}
PID = "p_00000000000000d1"
_n = [0]


class Uhr:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def neu(scripts=None, uhr=None):
    _n[0] += 1
    d = T / f"r{_n[0]}"
    d.mkdir()
    uhr = uhr or Uhr()
    store = nt.TaskStore(d / "tasks", clock=uhr)
    fake = nt.FakeTransport(scripts)
    r = ta.TaskRunner(store, fake)
    r.start(thread=False)
    svc = ta.TasksService(store, r, device_info=lambda did: DEVICES.get(did), project_known=lambda p: p == PID,
                          clock=uhr, retention_days=30)
    app = FastAPI()
    app.router.routes.extend(ta.build_routes(svc))
    return store, fake, r, svc, TestClient(app), uhr


def lauf(r, n=2):
    for _ in range(n):
        r.step()
        r.join_pumps()


DEV = lambda d: {"x-nuorb-device": d}  # noqa: E731


class Steer(unittest.TestCase):
    def test_zusatzanweisung(self):
        store, fake, r, svc, c, _ = neu([[{"event": "tool.started", "tool": "terminal", "tool_call_id": "c1"}]])
        tid = c.post("/api/tasks", json={"title": "t", "prompt": "p", "kind": "general"}).json()["task"]["id"]
        r1 = c.post(f"/api/tasks/{tid}/steer", json={"text": "bitte auch Tests"})
        self.assertEqual((r1.status_code, r1.json()["code"]), (409, "invalid_transition"), "noch nicht gestartet")
        lauf(r, 1)
        self.assertEqual(store.get(tid)["state"], "running")
        r1 = c.post(f"/api/tasks/{tid}/steer", json={"text": "bitte auch Tests", "idempotency_key": "s-1"})
        self.assertEqual(r1.status_code, 200, r1.text)
        self.assertEqual([x for x in fake.calls if x[0] == "steer"], [("steer", "run_1", "bitte auch Tests")])
        self.assertTrue(c.post(f"/api/tasks/{tid}/steer", json={"text": "bitte auch Tests", "idempotency_key": "s-1"}).json()["replayed"])
        self.assertEqual(len([x for x in fake.calls if x[0] == "steer"]), 1, "Wiederholung schickt nichts")
        self.assertEqual(store.get(tid)["steers"], 1)
        fake.fail_steer = nt.TransportError("HTTP 409", definite=True, status=409)
        r2 = c.post(f"/api/tasks/{tid}/steer", json={"input": "noch was"})   # alter Name input
        self.assertEqual((r2.status_code, r2.json()["code"]), (409, "not_accepted"))
        self.assertEqual(c.post(f"/api/tasks/{tid}/steer", json={"text": ""}).status_code, 400)
        self.assertEqual(c.post(f"/api/tasks/{tid}/steer", json={"text": "a", "input": "b"}).status_code, 400)

    def test_nicht_zugestellte_zusatzanweisung_als_notiz(self):
        store, fake, r, svc, c, _ = neu([[{"event": "run.completed", "pending_steer": "zu spät"}]])
        tid = store.create("t", "p").task["id"]
        lauf(r)
        self.assertIn("zu spät", json.dumps(store.events(tid), ensure_ascii=False))


class Rueckfrage(unittest.TestCase):
    Q = {"event": "clarify.request", "prompt_id": "c-9", "execution_generation": 3, "question": "Welche Python-Version?",
         "choices": ["3.12", "3.14"], "multi_select": False}

    def test_frage_antwort_und_weiter(self):
        store, fake, r, svc, c, _ = neu([[self.Q]])
        tid = c.post("/api/tasks", json={"title": "t", "prompt": "p", "kind": "general"}).json()["task"]["id"]
        lauf(r, 1)
        t = store.get(tid)
        self.assertEqual((t["state"], t["reason"]), ("waiting_for_approval", "clarify_request"))
        self.assertEqual(t["pending_input"]["question"], "Welche Python-Version?")
        self.assertIsNone(t["pending_approval"])
        self.assertTrue([x for x in store.list() if x["id"] == tid][0]["input"])
        # Freigabe-Route trifft keine Rückfrage
        ra = c.post(f"/api/tasks/{tid}/approval", json={"decision": "once", "request_id": "c-9"})
        self.assertEqual(ra.status_code, 409)
        self.assertEqual([x for x in fake.calls if x[0] == "approval"], [])
        rr = c.post(f"/api/tasks/{tid}/answer", json={"answer": "3.14", "request_id": "c-9", "execution_generation": 3})
        self.assertEqual(rr.status_code, 200, rr.text)
        self.assertEqual([x for x in fake.calls if x[0] == "clarify"],
                         [("clarify", "run_1", {"request_id": "c-9", "execution_generation": 3, "answer": "3.14"})])
        t = store.get(tid)
        self.assertEqual((t["state"], t["pending_input"]), ("running", None))
        self.assertEqual(c.post(f"/api/tasks/{tid}/answer", json={"answer": "x", "request_id": "c-9"}).json()["code"],
                         "invalid_transition", "keine offene Frage")

    def test_hermes_lehnt_ab_aufgabe_wartet_weiter(self):
        store, fake, r, svc, c, _ = neu([[self.Q]])
        fake.fail_clarify = nt.TransportError("HTTP 404", definite=True, status=404)   # z. B. ohne Session-Authority
        tid = store.create("t", "p").task["id"]
        lauf(r, 1)
        rr = c.post(f"/api/tasks/{tid}/answer", json={"answer": "3.14", "request_id": "c-9", "execution_generation": 3})
        self.assertEqual((rr.status_code, rr.json()["code"]), (409, "not_accepted"))
        self.assertEqual(store.get(tid)["state"], "waiting_for_approval")
        self.assertTrue(store.get(tid)["pending_input"])

    def test_antwortereignis_von_hermes(self):
        store, fake, r, svc, c, _ = neu([[self.Q, {"event": "clarify.responded"}, {"event": "run.completed"}]])
        tid = store.create("t", "p").task["id"]
        lauf(r)
        self.assertEqual(store.get(tid)["state"], "completed")


class Abzweigen(unittest.TestCase):
    def test_fork_neue_sitzung_und_verweise(self):
        store, fake, r, svc, c, _ = neu([[{"event": "run.completed"}], [{"event": "run.completed"}]])
        src = c.post("/api/tasks", json={"title": "Quelle", "prompt": "p", "kind": "general"}).json()["task"]["id"]
        lauf(r)
        old_sid = store.get(src)["session_id"]
        body = {"title": "Zweig", "prompt": "Mach es anders", "from_seq": 3, "idempotency_key": "f-1"}
        rf = c.post(f"/api/tasks/{src}/fork", json=body)
        self.assertEqual(rf.status_code, 200, rf.text)
        new = rf.json()["task"]
        self.assertNotEqual(new["session_id"], old_sid)
        self.assertEqual(new["forked_from"], {"task": src, "seq": 3, "session": old_sid})
        self.assertEqual(store.get(src)["forks"], [new["id"]])
        (fc,) = [x for x in fake.calls if x[0] == "fork"]
        self.assertEqual((fc[1], fc[2], fc[3]), (old_sid, new["session_id"], f"Zweig · {new['session_id'][-8:]}"))
        self.assertEqual(fake.hermes_sessions[old_sid]["end_reason"], "branched")
        self.assertTrue(c.post(f"/api/tasks/{src}/fork", json=body).json()["replayed"])
        self.assertEqual(len([t for t in store.list() if t.get("forked_from") == src]), 1)
        lauf(r)
        self.assertEqual(store.get(new["id"])["state"], "completed")
        self.assertEqual([x[1]["session_id"] for x in fake.calls if x[0] == "start"][-1], new["session_id"])
        s = c.get(f"/api/tasks/{new['id']}/sessions").json()["sessions"]
        self.assertEqual([(x["relation"], x["status"]) for x in s], [("own", "ok"), ("parent", "ok")])
        s = c.get(f"/api/tasks/{src}/sessions").json()["sessions"]
        self.assertEqual([x["relation"] for x in s], ["own", "fork"])

    def test_fork_nur_wenn_nicht_aktiv_und_ohne_lauf_ohne_hermes(self):
        store, fake, r, svc, c, _ = neu([[{"event": "tool.started", "tool": "x", "tool_call_id": "c"}]])
        tid = c.post("/api/tasks", json={"title": "t", "prompt": "p", "kind": "general"}).json()["task"]["id"]
        frisch = c.post(f"/api/tasks/{tid}/fork", json={"title": "z", "prompt": "p"})   # noch nie gelaufen
        self.assertEqual(frisch.status_code, 200)
        self.assertEqual([x for x in fake.calls if x[0] == "fork"], [], "ohne Sitzung kein Hermes-Fork")
        store.cancel(frisch.json()["task"]["id"])
        lauf(r, 1)
        self.assertEqual(store.get(tid)["state"], "running")
        self.assertEqual(c.post(f"/api/tasks/{tid}/fork", json={"title": "z", "prompt": "p"}).status_code, 409)

    def test_hermes_fork_scheitert(self):
        store, fake, r, svc, c, _ = neu([[{"event": "run.completed"}]])
        tid = store.create("t", "p").task["id"]
        lauf(r)
        fake.fork_session = lambda *a: (_ for _ in ()).throw(nt.TransportError("weg"))
        rr = c.post(f"/api/tasks/{tid}/fork", json={"title": "z", "prompt": "p"})
        self.assertEqual(rr.status_code, 400)
        self.assertEqual(len(store.list()), 1, "nichts angelegt")


class Rechte(unittest.TestCase):
    def test_geraete_nur_eigene_und_coding_bei_projekten(self):
        store, fake, r, svc, c, _ = neu([[{"event": "tool.started", "tool": "x", "tool_call_id": "c"}]] * 3)
        fremd = c.post("/api/tasks", json={"title": "Admin", "prompt": "p", "kind": "general"}).json()["task"]["id"]
        for action, body in (("steer", {"text": "x"}), ("answer", {"answer": "x"}), ("fork", {"title": "x", "prompt": "p"}),
                             ("archive", {}), ("unarchive", {})):
            self.assertEqual(c.post(f"/internal/tasks/{fremd}/{action}", json=body, headers=DEV(A)).status_code, 404)
        self.assertEqual(c.get(f"/internal/tasks/{fremd}/sessions", headers=DEV(A)).status_code, 404)
        # Projekt-Aufgabe eines Geräts mit Recht, das Recht danach entzogen: Steer und Abzweigen gesperrt
        proj = c.post("/internal/tasks", json={"title": "P", "prompt": "p", "project": PID}, headers=DEV(C)).json()["task"]["id"]
        DEVICES[C] = {"coding": False}
        try:
            for action, body in (("steer", {"text": "x"}), ("answer", {"answer": "x"}), ("fork", {"title": "x", "prompt": "p"})):
                rr = c.post(f"/internal/tasks/{proj}/{action}", json=body, headers=DEV(C))
                self.assertEqual((rr.status_code, rr.json()["code"]), (403, "forbidden"), action)
        finally:
            DEVICES[C] = {"coding": True}
        # eigene allgemeine Aufgabe ohne Recht: Steer erlaubt
        own = c.post("/internal/tasks", json={"title": "A", "prompt": "p"}, headers=DEV(A)).json()["task"]["id"]
        store.cancel(fremd)
        store.cancel(proj)
        lauf(r, 2)
        self.assertEqual(store.get(own)["state"], "running")
        self.assertEqual(c.post(f"/internal/tasks/{own}/steer", json={"text": "x"}, headers=DEV(A)).status_code, 200)

    def test_kette_pruefen_nur_admin(self):
        store, fake, r, svc, c, _ = neu()
        tid = c.post("/internal/tasks", json={"title": "A", "prompt": "p"}, headers=DEV(A)).json()["task"]["id"]
        self.assertTrue(c.get(f"/api/tasks/{tid}/verify").json()["ok"])
        self.assertIn(c.get(f"/internal/tasks/{tid}/verify", headers=DEV(A)).status_code, (404, 405))


class Archiv(unittest.TestCase):
    def test_archivieren_filter_und_frist(self):
        store, fake, r, svc, c, uhr = neu()
        a = c.post("/api/tasks", json={"title": "a", "prompt": "p", "kind": "general"}).json()["task"]["id"]
        b = c.post("/api/tasks", json={"title": "b", "prompt": "p", "kind": "general"}).json()["task"]["id"]
        self.assertEqual(c.post(f"/api/tasks/{a}/archive", json={}).status_code, 409, "wartende nicht archivieren")
        c.post(f"/api/tasks/{a}/cancel", json={})
        self.assertTrue(c.post(f"/api/tasks/{a}/archive", json={}).json()["task"]["archived"])
        ids = lambda q: sorted(t["id"] for t in c.get("/api/tasks" + q).json()["tasks"])
        self.assertEqual(ids(""), [b], "Standard: Archiv ausgeblendet")
        self.assertEqual(ids("?archived=1"), [a])
        self.assertEqual(ids("?archived=all"), sorted([a, b]))
        self.assertEqual(c.get("/api/tasks?archived=ja").status_code, 400)
        self.assertFalse(c.get("/api/tasks?archived=1").json()["tasks"][0]["retention_due"])
        uhr.t += 31 * 86400
        e = c.get("/api/tasks?archived=1").json()
        self.assertTrue(e["tasks"][0]["retention_due"])
        self.assertEqual(e["retention_days"], 30)
        self.assertTrue((store.root / a / "events.jsonl").exists(), "nie automatisch gelöscht")
        self.assertFalse(c.post(f"/api/tasks/{a}/unarchive", json={}).json()["task"]["archived"])

    def test_archivierte_pausierte_erst_zurueckholen(self):
        store, *_ = neu()
        tid = store.create("t", "p").task["id"]
        store.pause(tid)
        store.archive(tid, True)
        with self.assertRaises(nt.InvalidTransition):
            store.resume(tid)
        store.archive(tid, False)
        self.assertEqual(store.resume(tid).task["state"], "queued")

    def test_frist_aus_tasks_json(self):
        d = T / "conf-ret"
        d.mkdir()
        (d / "tasks.json").write_text(json.dumps({"retention_days": 7}))
        self.assertEqual(ta.load_config(d)["retention_days"], 7)
        (d / "tasks.json").write_text(json.dumps({"retention_days": 0}))
        self.assertEqual(ta.load_config(d)["retention_days"], ta.DEFAULT_RETENTION_DAYS)


class Rotation(unittest.TestCase):
    def setUp(self):
        self.alt = nt.ROTATE_AT
        nt.ROTATE_AT = 6000

    def tearDown(self):
        nt.ROTATE_AT = self.alt

    def fuellen(self, store, tid, n):
        for i in range(n):
            store.record(tid, [{"type": "note", "data": {"text": f"Eintrag {i} " + "x" * 400}}], check_budget=False)

    def test_segmente_und_kette(self):
        store, *_ = neu()
        tid = store.create("t", "p").task["id"]
        self.fuellen(store, tid, 40)
        t = store.get(tid)
        self.assertGreaterEqual(len(t["segments"]), 2)
        for seg in t["segments"]:
            self.assertEqual(os.stat(store.root / tid / seg).st_mode & 0o777, 0o600)
        self.assertLess((store.root / tid / "events.jsonl").stat().st_size, 6000 + 8000)
        v = store.verify_chain(tid)
        self.assertEqual((v["ok"], v["segments"]), (True, len(t["segments"])))
        self.assertEqual(v["records"], v["seq"], "alle Einträge seit seq 1 geprüft")
        frisch = nt.TaskStore(store.root)
        self.assertEqual(frisch.get(tid)["state"], "queued")
        self.assertEqual(json.loads((store.root / tid / "state.json").read_text())["seq"], v["seq"])
        self.fuellen(frisch, tid, 3)   # weiterschreiben nach Neustart
        self.assertTrue(frisch.verify_chain(tid)["ok"])

    def test_manipuliertes_oder_fehlendes_segment(self):
        import gzip
        store, *_ = neu()
        tid = store.create("t", "p").task["id"]
        self.fuellen(store, tid, 20)
        seg = store.root / tid / store.get(tid)["segments"][0]
        raw = gzip.decompress(seg.read_bytes()).replace(b"Eintrag 1 ", b"Eintrag X ")
        seg.write_bytes(gzip.compress(raw))
        os.chmod(seg, 0o600)
        with self.assertRaises(nt.Corrupt):
            store.verify_chain(tid)
        svc = ta.TasksService(store, None)
        self.assertFalse(svc.verify(tid)["ok"])
        seg.unlink()
        with self.assertRaises(nt.TaskLocked):
            nt.TaskStore(store.root).get(tid)

    def test_absturz_direkt_nach_der_rotation(self):
        store, *_ = neu()
        tid = store.create("t", "p").task["id"]
        snap = None
        for _ in range(30):
            before = (store.root / tid / "state.json").read_bytes()
            segs = len(store.get(tid)["segments"])
            store.record(tid, [{"type": "note", "data": {"text": "x" * 400}}], check_budget=False)
            if len(store.get(tid)["segments"]) > segs:
                snap = before
                break
        self.assertIsNotNone(snap)
        # Zustand wie nach Absturz zwischen neuem Protokoll und Abbild: Abbild vom Stand vor dem Checkpoint
        lines = (store.root / tid / "events.jsonl").read_bytes().splitlines()
        first = json.loads(lines[0])
        s = json.loads(snap)
        if s["seq"] == first["seq"] - 2:   # Abbild vor dem auslösenden Eintrag: auf den Checkpoint-Stand bringen
            s = {"v": 1, "seq": first["seq"] - 1, "head": first["prev"], "task": first["events"][0]["data"]["state"]}
        (store.root / tid / "state.json").write_text(json.dumps(s, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
        os.chmod(store.root / tid / "state.json", 0o600)
        t = nt.TaskStore(store.root).get(tid)
        self.assertEqual(t["id"], tid)
        self.assertEqual(json.loads((store.root / tid / "state.json").read_text())["seq"], first["seq"])

    def test_protokoll_ohne_checkpoint_gesperrt(self):
        store, *_ = neu()
        tid = store.create("t", "p").task["id"]
        self.fuellen(store, tid, 20)
        lines = (store.root / tid / "events.jsonl").read_bytes().splitlines(keepends=True)
        (store.root / tid / "events.jsonl").write_bytes(b"".join(lines[1:]))   # Checkpoint entfernt
        with self.assertRaises(nt.TaskLocked):
            nt.TaskStore(store.root).get(tid)


class Weiterleitung(unittest.TestCase):
    def test_neue_aktionen_und_sitzungen(self):
        seen = []
        tok = T / "tok"
        tok.write_text("t" * 20)

        def panel(req):
            seen.append((req.method, str(req.url), req.content))
            return httpx.Response(200, json={"ok": True})
        app = FastAPI()
        app.router.routes.extend(ut.routes(ut.Forwarder("https://127.0.0.1:8444", tok,
                                                        transport=httpx.MockTransport(panel)), lambda r: A))
        c = TestClient(app)
        tid = "t_0123456789abcdef"
        for action in ("steer", "answer", "fork", "archive", "unarchive"):
            self.assertEqual(c.post(f"/api/tasks/{tid}/{action}", json={"x": 1}).status_code, 200, action)
        self.assertEqual(c.get(f"/api/tasks/{tid}/sessions").status_code, 200)
        self.assertEqual(c.get("/api/tasks?archived=all").status_code, 200)
        self.assertEqual(c.get("/api/tasks?archived=bla").status_code, 400)
        self.assertEqual(c.post(f"/api/tasks/{tid}/quarantine", json={}).status_code, 404)
        self.assertIn(c.get(f"/api/tasks/{tid}/verify").status_code, (404, 405))
        urls = [u for _, u, _ in seen]
        self.assertIn(f"https://127.0.0.1:8444/internal/tasks/{tid}/steer", urls)
        self.assertIn(f"https://127.0.0.1:8444/internal/tasks/{tid}/sessions", urls)
        self.assertIn("https://127.0.0.1:8444/internal/tasks?archived=all", urls)


class PanelSeite(unittest.TestCase):
    def test_ids_und_texte(self):
        import re
        import shutil
        import subprocess
        js = (APP / "pages/coding.js").read_text(encoding="utf-8")
        html = (APP / "pages/parts/coding.html").read_text(encoding="utf-8")
        for i in ("cdInput", "cdInSend", "cdSteerSend", "cdFork", "cdArchive", "cdShowArchived", "cdSessLoad", "cdVerify"):
            self.assertIn(f'id="{i}"', html)
            self.assertIn(f'$("{i}")', js)
        self.assertNotRegex(js + html, "[–—]")
        self.assertNotIn("innerHTML", js)
        for k in re.findall(r'data-t="([^"]+)"', html):
            self.assertIn(f"{k}:", js, k)
        node = shutil.which("node")
        if node:
            self.assertEqual(subprocess.run([node, "--check", str(APP / "pages/coding.js")]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
