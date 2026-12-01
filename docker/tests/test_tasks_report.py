"""M10-13: Abschlussbericht (nuorb_task_report.py) und Weiterführen in derselben Hermes-Sitzung (continue)."""
from __future__ import annotations

import json
import sys
import unittest
from unittest import mock

import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient

from _lade import APP, lade, temp_ordner

T = temp_ordner("tasks-report")
sys.path.insert(0, str(APP))
nt = lade("nuorb_tasks", APP / "nuorb_tasks.py", {})
nf = lade("nuorb_task_feed", APP / "nuorb_task_feed.py", {})
nr = lade("nuorb_task_report", APP / "nuorb_task_report.py", {})
ta = lade("tasks_api", APP / "tasks_api.py", {})
ut = lade("ui_tasks_report_test", APP / "ui_tasks.py", {})
A, B = "d_aaaaaaaaaaaa", "d_bbbbbbbbbbbb"
PID = "p_00000000000000c1"
DIFF = "--- a/x.py\n+++ b/x.py\n@@ -1,2 +1,3 @@\n-alt\n--- kein Kopf\n+neu\n+++ auch keiner\n+drei\n"
_n = [0]


class Uhr:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        self.t += 1
        return self.t


def neu(scripts=None, **kw):
    _n[0] += 1
    d = T / f"r{_n[0]}"
    d.mkdir()
    store = nt.TaskStore(d / "tasks", clock=Uhr())
    fake = nt.FakeTransport(scripts)
    r = ta.TaskRunner(store, fake, **kw)
    r.start(thread=False)
    svc = ta.TasksService(store, r, device_info=lambda did: {A: {}, B: {}}.get(did))
    app = FastAPI()
    app.router.routes.extend(ta.build_routes(svc))
    return store, fake, r, svc, TestClient(app)


def lauf(r, n=3):
    for _ in range(n):
        r.step()
        r.join_pumps()


def werkzeug(i, tool, preview, error=False, ergebnis=""):
    return [{"event": "tool.started", "tool": tool, "tool_call_id": f"c{i}", "preview": preview},
            {"event": "tool.completed", "tool": tool, "tool_call_id": f"c{i}", "error": error, "duration": 0,
             "preview": ergebnis}]


def codes(rep):
    return [o["code"] for o in rep["open"]]


class Bericht(unittest.TestCase):
    def machen(self, ereignisse, **kw):
        store, fake, r, svc, c = neu([ereignisse], **kw)
        tid = svc.create("admin", {"title": "Titel", "prompt": "P", "kind": "general"})["task"]["id"]
        lauf(r)
        rep = c.get(f"/api/tasks/{tid}/report").json()["report"]
        self.assertEqual(rep, svc.report(tid)["report"], "gleiche Aufgabe, gleicher Bericht")
        self.assertEqual(rep["verification"]["label"], {"de": "nicht geprüft", "en": "not verified"})
        self.assertIn("not_verified", codes(rep))
        self.assertNotRegex(json.dumps(rep, ensure_ascii=False).lower(), "erfolgreich|success")
        return store, svc, tid, rep

    def test_fertig_mit_diff_und_gruenen_tests_bleibt_ungeprueft(self):
        patch = json.dumps({"success": True, "diff": DIFF, "files_modified": ["x.py"]})
        store, svc, tid, rep = self.machen(
            [*werkzeug(1, "patch", "x.py", ergebnis=patch), *werkzeug(2, "terminal", "pytest -q token=abc123geheim"),
             *werkzeug(3, "terminal", "npm run test", error=True), *werkzeug(4, "terminal", "ls pytest_dir"),
             {"event": "run.completed", "usage": {"input_tokens": 70, "output_tokens": 30}}])
        self.assertEqual((rep["state"], rep["final"], rep["verification"]["agent_finished"]), ("completed", True, True))
        self.assertEqual((rep["tests"]["status"], rep["tests"]["seen_count"]), ("not_verified", 2))
        self.assertEqual([s["observed"] for s in rep["tests"]["seen"]], ["no_error_reported", "error_reported"])
        self.assertNotIn("abc123geheim", json.dumps(rep))
        self.assertEqual({k: rep["changes"][k] for k in ("captured", "files", "added", "removed", "at_least")},
                         {"captured": "partial", "files": ["x.py"], "added": 3, "removed": 2, "at_least": True},
                         "terminal kann mehr geändert haben")
        u = rep["usage"]
        self.assertEqual([(u[k]["value"], u[k]["source"]) for k in ("tokens_in", "tokens_out", "tool_calls", "steps", "cost")],
                         [(70, "reported"), (30, "reported"), (4, "measured"), (None, "not_reported"),
                          (None, "not_determined")])
        self.assertEqual((u["tokens_complete"], u["runtime_s"]["source"], u["cost"]["label"]["de"]),
                         (True, "measured", "nicht ermittelt"))
        self.assertEqual(codes(rep), ["failed_actions", "diff_incomplete", "not_verified"])
        self.assertEqual((rep["next"]["how"], rep["next"]["session_id"]), ("continue", store.get(tid)["session_id"]))

    def test_nur_schreibwerkzeuge_vollstaendig_erfasst(self):
        patch = json.dumps({"success": True, "diff": DIFF, "files_modified": ["x.py"]})
        anfang = [*werkzeug(1, "read_file", "x.py"), *werkzeug(2, "patch", "x.py", ergebnis=patch)]
        ende = [{"event": "run.completed"}]
        rep = self.machen(anfang + ende)[3]
        self.assertEqual((rep["changes"]["captured"], rep["changes"]["at_least"]), ("full", False))
        rep = self.machen(anfang + werkzeug(3, "execute_code", "x") + ende)[3]
        self.assertEqual(rep["changes"]["captured"], "partial")
        rep = self.machen(werkzeug(1, "read_file", "x") + ende)[3]
        self.assertEqual((rep["changes"]["captured"], rep["changes"]["added"]), ("none", None), "nichts behaupten")
        self.assertIn("diff_incomplete", codes(rep))

    def test_abbruch_ohne_verbrauch_und_unbekannte_aktion(self):
        store, svc, tid, rep = self.machen([{"event": "tool.started", "tool": "terminal", "tool_call_id": "c", "preview": "x"}])
        self.assertEqual((rep["final"], rep["next"]["how"], rep["time"]["ended_at"]), (False, "steer", None))
        self.assertIn("not_finished", codes(rep))
        svc.command("admin", tid, "cancel", {})
        rep = svc.report(tid)["report"]
        self.assertEqual((rep["next"]["how"], rep["final"], rep["label"]), ("cancelling", False, "Wird abgebrochen"))
        self.assertIn("not_finished", codes(rep))
        svc.runner.adapter.handle_event(tid, {"event": "run.cancelled"})
        rep = svc.report(tid)["report"]
        self.assertEqual((rep["next"]["how"], rep["next"]["needs_acknowledge"]), ("continue", True))
        self.assertEqual(codes(rep), ["unknown_actions", "diff_incomplete", "usage_incomplete",
                                      "not_verified"])
        self.assertEqual((rep["usage"]["tokens_in"]["source"], rep["usage"]["tokens_complete"]), ("not_reported", False))

    def test_kosten_geschaetzt_und_gemeldet(self):
        task = self.machen([{"event": "run.completed"}])[0].list()[0]
        self.assertEqual(task["state"], "completed")
        for usage, soll in (({"cost": 0.5, "cost_estimated": True}, (0.5, "estimated")),
                            ({"cost": 0.5, "cost_estimated": False}, (0.5, "reported")),
                            ({"cost": 0, "cost_estimated": True}, (0, "estimated"))):
            t = {"usage": {**nt._new_usage(), **usage}, "attempt": 1}
            c = nr._usage(t)[0]["cost"]
            self.assertEqual((c["value"], c["source"]), soll)

    def test_endzeit_trotz_archivieren_und_rotation(self):
        store, svc, tid, rep = self.machen([{"event": "run.completed"}])
        ende = rep["time"]["ended_at"]
        self.assertEqual(rep["time"]["elapsed_s"], ende - rep["time"]["created_at"])
        with mock.patch.object(nt, "ROTATE_AT", 100):
            store.archive(tid)
        self.assertEqual(len(store.get(tid)["segments"]), 1)
        self.assertEqual(svc.report(tid)["report"]["time"]["ended_at"], ende)
        with mock.patch.object(nt, "ROTATE_AT", 100):
            for i in range(4):
                store.archive(tid, bool(i % 2))
        self.assertIsNone(svc.report(tid)["report"]["time"]["ended_at"], "zu weit zurück: nicht bekannt statt geraten")

    def test_naechster_schritt_je_zustand(self):
        t = {"state": "", "attempt": 1, "actions": {}, "run_active": False, "session_id": "s", "budget": dict(nt.DEFAULT_BUDGET),
             "usage": nt._new_usage()}
        for st, how in (("queued", "wait"), ("planning", "wait"), ("running", "steer"), ("waiting_for_approval", "approval"),
                        ("paused", "resume"), ("interrupted", "resume"), ("completed", "continue"), ("failed", "continue"),
                        ("cancelled", "continue"), ("timed_out", "continue")):
            self.assertEqual(nr.next_step({**t, "state": st})["how"], how, st)
        self.assertEqual(nr.next_step({**t, "state": "waiting_for_approval", "pending_input": {"x": 1}})["how"], "answer")
        self.assertEqual(nr.next_step({**t, "state": "cancelled", "attempt": 0})["how"], "new")
        voll = {**t, "state": "paused", "usage": {**t["usage"], "tool_calls": 400}}
        self.assertTrue(nr.next_step(voll)["needs_budget"])

    def test_diff_zaehlen(self):
        self.assertEqual(nr.diff_lines(DIFF), (3, 2, ["x.py"]))
        self.assertEqual(nr.diff_lines("--- /dev/null\n+++ b/neu\n@@ -0,0 +1 @@\n+x\n\\ No newline at end of file\n"),
                         (1, 0, ["neu"]))
        self.assertEqual(nr.diff_lines("+ohne Kopf\n-auch"), (0, 0, []), "abgeschnittener Anfang zählt nicht")
        self.assertEqual(nr.diff_lines(""), (0, 0, []))

    def test_alte_aufgabe_ohne_neue_felder(self):
        from test_tasks_loops import AlteDatei
        rep = nr.build(dict(AlteDatei.ABBILD), None)
        self.assertEqual((rep["state"], rep["next"]["how"], rep["usage"]["tokens_complete"]),
                         ("interrupted", "resume", False))


class Schrittbudget(unittest.TestCase):
    """Security-Review Bündel B7: max_steps wirkt bei echten Läufen nicht und darf nicht so aussehen."""

    def test_kleinere_werte_abgelehnt(self):
        store, fake, r, svc, c = neu()
        body = {"title": "t", "prompt": "p", "kind": "general", "budget": {"max_steps": 199}, "idempotency_key": "k"}
        a = c.post("/api/tasks", json=body)
        self.assertEqual((a.status_code, "je Lauf" in a.text, store.list(), store.key_known("k")), (400, True, [], False))
        for wert in (200, 5000, None):
            self.assertEqual(c.post("/api/tasks", json={**body, "budget": {"max_steps": wert}, "idempotency_key": f"k{wert}"}).status_code, 200)
        with store.acting_as("admin"):      # vor dem Update angelegt, die Wiederholung kommt danach
            alt = store.create("t", "p", budget={"max_steps": 199}, key="k").task["id"]
        self.assertEqual(c.post("/api/tasks", json=body).json()["task"]["id"], alt)

    def test_vorhandene_aufgaben_gehen_weiter(self):
        store, fake, r, svc, c = neu([[{"event": "run.completed"}], [{"event": "run.completed"}]])
        with store.acting_as("admin"):
            tid = store.create("t", "p", budget={"max_steps": 5}).task["id"]
            store.pause(tid)
        self.assertEqual(c.post(f"/api/tasks/{tid}/resume", json={}).status_code, 200)
        lauf(r)
        self.assertEqual(c.get(f"/api/tasks/{tid}").json()["task"]["state"], "completed")
        self.assertEqual(c.post(f"/api/tasks/{tid}/continue", json={"prompt": "x", "budget": {"max_steps": 4}}).status_code, 400)
        a = c.post(f"/api/tasks/{tid}/continue", json={"prompt": "x", "budget": {"max_steps": 5}})
        self.assertEqual((a.status_code, a.json()["task"]["budget"]["max_steps"]), (200, 5))

    def test_vorgabe_des_betreibers_bleibt_nutzbar(self):
        store, fake, r, svc, c = neu()
        store.default_budget["max_steps"] = 50      # tasks.json eines Betreibers
        self.assertEqual(c.post("/api/tasks", json={"title": "t", "prompt": "p", "kind": "general"}).status_code, 200)

    def test_nirgends_als_wirksam(self):
        store, fake, r, svc, c = neu()
        tid = c.post("/api/tasks", json={"title": "t", "prompt": "p", "kind": "general"}).json()["task"]["id"]
        for antwort in (c.get("/api/tasks").json(), c.get(f"/api/tasks/{tid}").json()["task"],
                        c.get(f"/api/tasks/{tid}/report").json()["report"]):
            self.assertEqual(antwort.get("budget_not_enforced"), ["max_steps"])
        js = (APP / "pages/coding.js").read_text(encoding="utf-8")
        html = (APP / "pages/parts/coding.html").read_text(encoding="utf-8")
        for text in (js, html):
            self.assertNotIn("cdBSteps", text)
            self.assertNotRegex(text, "[–—]")
        self.assertNotRegex(js, r"b\.max_steps|out\.max_steps")
        self.assertIn("nur je Lauf", js)


class Weiterfuehren(unittest.TestCase):
    def fertig(self, quelle="admin", ereignisse=None, **kw):
        store, fake, r, svc, c = neu([ereignisse or [{"event": "run.completed"}]], **kw)
        tid = svc.create(quelle, {"title": "Titel", "prompt": "Erster", "kind": "general"})["task"]["id"]
        lauf(r)
        return store, fake, r, svc, c, tid

    def test_am_desktop_in_derselben_sitzung_weiter(self):
        """Szenario 2: Auftrag vom Handy, danach im Panel in derselben Hermes-Sitzung weiter."""
        store, fake, r, svc, c, tid = self.fertig(f"device:{A}")
        self.assertEqual(store.get(tid)["state"], "completed")
        fake.scripts.append([{"event": "run.completed"}])
        body = {"prompt": "Zweiter", "idempotency_key": "w-1"}
        ant = c.post(f"/api/tasks/{tid}/continue", json=body)
        self.assertEqual(ant.status_code, 200, ant.text)
        t = ant.json()["task"]
        self.assertEqual((t["title"], t["created_by"], t["continued_from"]),
                         ("Titel", "admin", {"task": tid, "route": "voice"}))
        self.assertTrue(c.post(f"/api/tasks/{tid}/continue", json=body).json()["replayed"])
        self.assertEqual(c.post(f"/api/tasks/{tid}/continue", json={**body, "prompt": "Anders"}).status_code, 409)
        lauf(r)
        starts = [x[1] for x in fake.calls if x[0] == "start"]
        self.assertEqual([(s["input"], s["session_id"]) for s in starts],
                         [("Erster", store.get(tid)["session_id"]), ("Zweiter", store.get(tid)["session_id"])])
        self.assertFalse([x for x in fake.calls if x[0] == "fork"])
        self.assertEqual((store.get(tid)["state"], store.get(tid)["continued_by"]), ("completed", [t["id"]]))
        self.assertEqual(svc.report(t["id"])["report"]["next"]["continued_from"], tid)
        self.assertEqual(nt.TaskStore(store.root).get(t["id"])["continued_from"]["task"], tid)
        self.assertTrue(store.verify_chain(tid)["ok"] and store.verify_chain(t["id"])["ok"])

    def test_geraet_nur_eigene(self):
        store, fake, r, svc, c, tid = self.fertig(f"device:{A}")
        kopf = lambda d: {"x-nuorb-device": d}
        for weg in ("continue", "report"):
            f = (lambda t, d: c.get(f"/internal/tasks/{t}/report", headers=kopf(d))) if weg == "report" else \
                (lambda t, d: c.post(f"/internal/tasks/{t}/continue", json={"prompt": "x"}, headers=kopf(d)))
            self.assertEqual((f(tid, B).status_code, f("t_" + "0" * 16, B).status_code), (404, 404))
            self.assertEqual(f(tid, B).json()["code"], "task_not_found")
            self.assertEqual(f(tid, "d_cccccccccccc").status_code, 403)
            self.assertEqual(f(tid, A).status_code, 200)

    def test_projektrecht_und_grenzen(self):
        store, fake, r, svc, c = neu()
        with store.acting_as(f"device:{A}"):
            tid = store.create("t", "p", project=PID).task["id"]
        store.begin_run(tid, route="coding")
        store.record(tid, [{"type": "run.ended", "data": {"status": "failed"}}, nt._tr("running", "failed", "x")])
        store.record(tid, [{"type": "action.finished", "data": {"id": "run:1"}}])
        with self.assertRaises(PermissionError):
            svc.command(f"device:{A}", tid, "continue", {"prompt": "x"})
        svc.device_info = lambda d: {"coding": True}
        svc.project_known = lambda p: False
        with self.assertRaises(nt.TaskNotFound):
            svc.command(f"device:{A}", tid, "continue", {"prompt": "x"})
        svc.project_known = lambda p: True
        svc.limits["create_per_hour_device"] = 1
        svc.clock = store.clock
        with self.assertRaises(ta.RateLimited):
            svc.command(f"device:{A}", tid, "continue", {"prompt": "x"})
        svc.limits["create_per_hour_device"] = 10
        self.assertEqual(svc.command(f"device:{A}", tid, "continue", {"prompt": "x"})["task"]["project"], PID)

    def test_abgelehnt(self):
        store, fake, r, svc, c, tid = self.fertig()
        post = lambda t, **b: c.post(f"/api/tasks/{t}/continue", json={"prompt": "x", **b})
        for b in ({"prompt": ""}, {"prompt": 1}, {"title": ""}, {"budget": []}, {"budget": {"x": 1}},
                  {"acknowledge_unknown": 1}):
            self.assertEqual(post(tid, **b).status_code, 400, b)
        offen = svc.create("admin", {"title": "o", "prompt": "p", "kind": "general"})["task"]["id"]
        self.assertEqual(post(offen).status_code, 409, "nicht beendet")
        svc.command("admin", offen, "cancel", {})
        self.assertEqual(post(offen).status_code, 409, "lief nie")
        folge = post(tid, budget={"max_tool_calls": 7}).json()["task"]
        self.assertEqual((folge["budget"]["max_tool_calls"], folge["budget"]["max_steps"]), (7, 200))
        self.assertEqual(post(tid).status_code, 409, "Sitzung hat schon eine offene Aufgabe")
        self.assertEqual(c.post(f"/api/tasks/{tid}/fork", json={"title": "f", "prompt": "p"}).status_code, 409,
                         "Abzweigen beendete die Sitzung der offenen Folgeaufgabe")
        svc.command("admin", folge["id"], "cancel", {})
        self.assertEqual(post(tid).status_code, 200, "abgebrochene Folgeaufgabe sperrt nicht")

    def test_nach_abzweigen_und_bei_gesperrter_folgeaufgabe(self):
        store, fake, r, svc, c, tid = self.fertig()
        self.assertEqual(c.post(f"/api/tasks/{tid}/fork", json={"title": "f", "prompt": "p"}).status_code, 200)
        self.assertEqual(c.post(f"/api/tasks/{tid}/continue", json={"prompt": "x"}).status_code, 409)
        store, fake, r, svc, c, tid = self.fertig()
        folge = c.post(f"/api/tasks/{tid}/continue", json={"prompt": "x"}).json()["task"]["id"]
        (store.root / folge / "state.json").write_bytes(b"{")
        self.assertEqual(c.post(f"/api/tasks/{tid}/continue", json={"prompt": "y"}).status_code, 409)

    def test_unklare_aktion_braucht_bestaetigung(self):
        store, fake, r, svc, c, tid = self.fertig(
            ereignisse=[{"event": "tool.started", "tool": "terminal", "tool_call_id": "c", "preview": "rm x"}])
        svc.command("admin", tid, "cancel", {})
        ant = c.post(f"/api/tasks/{tid}/continue", json={"prompt": "x", "acknowledge_unknown": True})
        self.assertEqual((ant.status_code, ant.json()["code"]), (409, "invalid_transition"), "der Run läuft noch")
        r.adapter.handle_event(tid, {"event": "run.cancelled"})
        ant = c.post(f"/api/tasks/{tid}/continue", json={"prompt": "x"})
        self.assertEqual((ant.status_code, ant.json()["code"]), (409, "needs_decision"))
        ant = c.post(f"/api/tasks/{tid}/continue", json={"prompt": "x", "acknowledge_unknown": True})
        self.assertEqual(ant.status_code, 200)

    def test_rueckverweis_nach_absturz_nachgeholt(self):
        store, fake, r, svc, c, tid = self.fertig()
        kw = {"title": "t", "prompt": "p", "key": "k1"}
        with mock.patch.object(store, "record", side_effect=nt.LogFull("voll")):
            a = store.continue_task(tid, **kw)
        self.assertEqual((a.task["continued_from"]["task"], store.get(tid).get("continued_by")), (tid, None))
        b = store.continue_task(tid, **kw)
        self.assertEqual((b.replayed, b.task["id"], store.get(tid)["continued_by"]), (True, a.task["id"], [a.task["id"]]))

    def test_nur_ueber_dasselbe_gateway(self):
        store, fake, r, svc, c, tid = self.fertig()
        folge = c.post(f"/api/tasks/{tid}/continue", json={"prompt": "x"}).json()["task"]["id"]
        with mock.patch.object(r, "_plan", return_value=("coding", "/workspace/x", None)):
            r.step()
        t = store.get(folge)
        self.assertEqual(t["state"], "queued")
        self.assertIn("anderen Gateway", t["blocked"])

    def test_ueber_die_oberflaeche(self):
        store, fake, r, svc, c, tid = self.fertig(f"device:{A}")
        tok = T / "report.token"
        tok.write_text("tok")
        ui = FastAPI()
        ui.router.routes.extend(ut.routes(ut.Forwarder("https://127.0.0.1:8444", tok,
                                                       transport=httpx.ASGITransport(app=c.app)), lambda q: A))
        u = TestClient(ui)
        self.assertEqual(u.get(f"/api/tasks/{tid}/report").json()["report"]["task"], tid)
        self.assertEqual(u.get("/api/tasks/x/report").status_code, 404)
        self.assertEqual(u.post(f"/api/tasks/{tid}/continue", json={"prompt": "x"}).json()["continued_from"], tid)


if __name__ == "__main__":
    unittest.main()
