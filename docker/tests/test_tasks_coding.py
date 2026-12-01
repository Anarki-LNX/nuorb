"""Coding-Weg: Aufgaben mit Sandbox-Projekt laufen über das Coding-Gateway (Arbeitsordner /workspace/<pfad>), allgemeine
über das Sprach-Gateway; ohne eingerichtetes Coding-Gateway bleiben Sandbox-Aufgaben queued mit Grund. Diffs aus den
Ergebnissen von write_file/patch (Hermes v0.23.4), volle Diffs aus der Sitzung, terminal als „unvollständig“.
Kein Netz: zwei FakeTransport (Sprache, Coding)."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _lade import APP, lade, temp_ordner

T = temp_ordner("tasks-coding")
sys.path.insert(0, str(APP))
nt = lade("nuorb_tasks", APP / "nuorb_tasks.py", {})
ta = lade("tasks_api_coding_test", APP / "tasks_api.py", {})
P_SBX, P_LOCAL, P_ARCH = "p_00000000000000b1", "p_00000000000000b2", "p_00000000000000b3"
PROJECTS = {P_SBX: {"id": P_SBX, "kind": "sandbox", "path": "apps/web", "archived": False},
            P_LOCAL: {"id": P_LOCAL, "kind": "local", "path": "x", "archived": False},
            P_ARCH: {"id": P_ARCH, "kind": "sandbox", "path": "alt", "archived": True}}
_n = [0]


def get_project(pid):
    if pid not in PROJECTS:
        raise KeyError(pid)
    return dict(PROJECTS[pid])


def neu(voice=None, coding=None, *, coding_on=True, ready=None):
    _n[0] += 1
    d = T / f"r{_n[0]}"
    d.mkdir()
    store = nt.TaskStore(d / "tasks")
    fv, fc = nt.FakeTransport(voice), (nt.FakeTransport(coding) if coding_on else None)
    r = ta.TaskRunner(store, fv, coding_transport=fc, project_get=get_project,
                      coding_ready=ready if ready is not None else (lambda: fc is not None))
    r.start(thread=False)
    return store, fv, fc, r


def lauf(r, n=3):
    for _ in range(n):
        r.step()
        r.join_pumps()


def patch_ergebnis(diff, files=("apps/web/a.py",)):
    return json.dumps({"success": True, "diff": diff, "files_modified": list(files)})


class Weg(unittest.TestCase):
    def test_sandbox_ohne_coding_gateway_bleibt_wartend(self):
        store, fv, fc, r = neu([[{"event": "run.completed"}]], coding_on=False)
        tid = store.create("t", "p", project=P_SBX).task["id"]
        lauf(r)
        t = store.get(tid)
        self.assertEqual((t["state"], t["blocked"]), ("queued", ta.CODING_NOT_SET))
        self.assertEqual(fv.calls, [], "nie still über das Sprach-Gateway")
        n = len(store.events(tid))
        lauf(r)
        self.assertEqual(len(store.events(tid)), n, "Grund nur einmal geschrieben")
        self.assertEqual([x["blocked"] for x in store.list()], [ta.CODING_NOT_SET])

    def test_schluessel_fehlt(self):
        store, fv, fc, r = neu(coding=[[{"event": "run.completed"}]], ready=lambda: False)
        tid = store.create("t", "p", project=P_SBX).task["id"]
        lauf(r)
        self.assertEqual(store.get(tid)["blocked"], ta.CODING_NOT_SET)
        self.assertEqual(fc.calls, [])

    def test_sandbox_ueber_coding_gateway(self):
        store, fv, fc, r = neu(coding=[[{"event": "tool.started", "tool": "terminal", "tool_call_id": "c1"},
                                        {"event": "tool.completed", "tool": "terminal", "tool_call_id": "c1"},
                                        {"event": "run.completed"}]])
        tid = store.create("t", "Baue die Seite", project=P_SBX).task["id"]
        lauf(r)
        t = store.get(tid)
        self.assertEqual((t["state"], t["run_route"], t["workdir"], t["blocked"]),
                         ("completed", "coding", "/workspace/apps/web", None))
        self.assertEqual(fv.calls, [])
        start = [c for c in fc.calls if c[0] == "start"][0]
        self.assertEqual(start[1]["input"], "Baue die Seite")
        self.assertIn("/workspace/apps/web", start[1]["instructions"])
        self.assertIn(("events", "run_1", -1), fc.calls)

    def test_allgemein_ueber_sprach_gateway(self):
        store, fv, fc, r = neu([[{"event": "run.completed"}]], [[{"event": "run.completed"}]])
        tid = store.create("t", "p").task["id"]
        lauf(r)
        t = store.get(tid)
        self.assertEqual((t["state"], t["run_route"]), ("completed", "voice"))
        self.assertNotIn("instructions", [c for c in fv.calls if c[0] == "start"][0][1])
        self.assertEqual(fc.calls, [])

    def test_andere_projektarten_und_archiv(self):
        store, fv, fc, r = neu([[]], [[]])
        a = store.create("t", "p", project=P_LOCAL).task["id"]
        b = store.create("t", "p", project=P_ARCH).task["id"]
        c = store.create("t", "p", project="p_00000000000000ff").task["id"]
        lauf(r)
        self.assertEqual(store.get(a)["blocked"], "Projektart local wird noch nicht ausgeführt")
        self.assertEqual(store.get(b)["blocked"], "Projekt archiviert oder unbekannt")
        self.assertEqual(store.get(c)["blocked"], "Projekt unbekannt oder nicht lesbar")
        self.assertEqual(fv.calls + fc.calls, [])

    def test_ungueltiger_projektpfad(self):
        PROJECTS["p_00000000000000b4"] = {"kind": "sandbox", "path": "../etc", "archived": False}
        try:
            store, fv, fc, r = neu(coding=[[]])
            tid = store.create("t", "p", project="p_00000000000000b4").task["id"]
            lauf(r)
            self.assertEqual(store.get(tid)["blocked"], "Projektordner ungültig")
            self.assertEqual(fc.calls, [])
        finally:
            del PROJECTS["p_00000000000000b4"]

    def test_stop_und_wiederanlauf_beim_richtigen_gateway(self):
        store, fv, fc, r = neu(coding=[[{"event": "tool.started", "tool": "terminal", "tool_call_id": "c1"}]])
        tid = store.create("t", "p", project=P_SBX).task["id"]
        lauf(r, 1)
        store.cancel(tid)
        lauf(r, 1)
        self.assertIn(("stop", "run_1"), fc.calls)
        self.assertNotIn(("stop", "run_1"), fv.calls)
        # Neustart: reconcile fragt das Coding-Gateway
        store2, fv2, fc2, r2 = neu(coding=[[{"event": "tool.started", "tool": "x", "tool_call_id": "c"}]])
        tid2 = store2.create("t", "p", project=P_SBX).task["id"]
        lauf(r2, 1)
        r2.release()
        r3 = ta.TaskRunner(nt.TaskStore(store2.root), fv2, coding_transport=fc2, project_get=get_project)
        r3.start(thread=False)
        self.assertIn(("get", "run_1"), fc2.calls)
        self.assertNotIn(("get", "run_1"), fv2.calls)
        self.assertEqual(nt.TaskStore(store2.root).get(tid2)["state"], "interrupted")

    def test_route_nur_bekannte_werte(self):
        store, fv, fc, r = neu()
        tid = store.create("t", "p").task["id"]
        with self.assertRaises(nt.TaskError):
            store.begin_run(tid, route="irgendwo")
        with self.assertRaises(nt.TaskError):
            nt.HermesRunsAdapter(store, fv).start(tid, route="coding")   # Adapter ohne Coding-Transport


class Diffs(unittest.TestCase):
    D1 = "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"

    def test_diff_aus_patch_ergebnis(self):
        store, fv, fc, r = neu(coding=[[{"event": "tool.started", "tool": "patch", "tool_call_id": "c1"},
                                        {"event": "tool.completed", "tool": "patch", "tool_call_id": "c1",
                                         "preview": patch_ergebnis(self.D1)},
                                        {"event": "run.completed"}]])
        tid = store.create("t", "p", project=P_SBX).task["id"]
        lauf(r)
        d = store.get(tid)["diff"]
        self.assertEqual((d["text"], d["files"], d["incomplete"], d["pending"]), (self.D1, ["apps/web/a.py"], False, []))
        self.assertNotIn(("messages", store.get(tid)["session_id"]), fc.calls, "volle Vorschau: keine Abfrage")

    def test_gekuerzte_vorschau_holt_vollen_diff_aus_der_sitzung(self):
        lang = "--- a/b.py\n+++ b/b.py\n" + "+zeile\n" * 300
        voll = patch_ergebnis(lang, ["apps/web/b.py"])
        store, fv, fc, r = neu(coding=[[{"event": "tool.started", "tool": "write_file", "tool_call_id": "c2"},
                                        {"event": "tool.completed", "tool": "write_file", "tool_call_id": "c2",
                                         "preview": voll[:497] + "..."},
                                        {"event": "run.completed"}]])
        tid = store.create("t", "p", project=P_SBX).task["id"]
        sid = store.get(tid)["session_id"]
        fc.sessions[sid] = [{"role": "assistant", "content": "x"}, {"role": "tool", "tool_call_id": "c2", "content": voll}]
        lauf(r)
        d = store.get(tid)["diff"]
        self.assertEqual((d["text"], d["pending"], d["incomplete"]), (lang, [], False))
        self.assertIn(("messages", sid), fc.calls)

    def test_sitzung_nicht_lesbar_heisst_nicht_verfuegbar(self):
        store, fv, fc, r = neu(coding=[[{"event": "tool.started", "tool": "patch", "tool_call_id": "c3"},
                                        {"event": "tool.completed", "tool": "patch", "tool_call_id": "c3",
                                         "preview": '{"success": true, "diff": "--- a/x\\n+++ b/x...'},
                                        {"event": "run.completed"}]])
        fc.fail_messages = nt.TransportError("weg")
        tid = store.create("t", "p", project=P_SBX).task["id"]
        lauf(r)
        t = store.get(tid)
        self.assertEqual(t["state"], "completed")
        self.assertTrue(t["diff"]["incomplete"])
        self.assertIn("Diff nicht verfügbar für 1 Werkzeugaufruf(e)", t["diff"]["notes"])
        self.assertEqual(t["diff"]["text"], "")

    def test_terminal_und_fehler(self):
        store, fv, fc, r = neu(coding=[[
            {"event": "tool.started", "tool": "terminal", "tool_call_id": "t1"},
            {"event": "tool.completed", "tool": "terminal", "tool_call_id": "t1", "preview": "ok"},
            {"event": "tool.started", "tool": "terminal", "tool_call_id": "t2"},
            {"event": "tool.completed", "tool": "terminal", "tool_call_id": "t2", "preview": "ok"},
            {"event": "tool.started", "tool": "patch", "tool_call_id": "p1"},
            {"event": "tool.completed", "tool": "patch", "tool_call_id": "p1", "error": True,
             "preview": patch_ergebnis("--- falsch\n")},
            {"event": "tool.started", "tool": "read_file", "tool_call_id": "r1"},
            {"event": "tool.completed", "tool": "read_file", "tool_call_id": "r1", "preview": '{"content": "x"}'},
            {"event": "run.completed"}]])
        tid = store.create("t", "p", project=P_SBX).task["id"]
        lauf(r)
        d = store.get(tid)["diff"]
        self.assertTrue(d["incomplete"])
        self.assertEqual(d["notes"], [nt.HermesRunsAdapter.SHELL_NOTE], "Hinweis nur einmal")
        self.assertEqual(d["text"], "", "fehlgeschlagener patch und read_file liefern keinen Diff")

    def test_diffs_werden_angehaengt_und_gekuerzt(self):
        groß = "--- a/g\n+++ b/g\n" + "+" + "y" * 100 + "\n" * 1
        evs = []
        for i in range(700):
            evs += [{"event": "tool.started", "tool": "patch", "tool_call_id": f"c{i}"},
                    {"event": "tool.completed", "tool": "patch", "tool_call_id": f"c{i}",
                     "preview": patch_ergebnis(groß + f"+nr {i}\n")}]
        store, fv, fc, r = neu(coding=[evs + [{"event": "run.completed"}]])
        tid = store.create("t", "p", project=P_SBX, budget={"max_tool_calls": 5000}).task["id"]
        lauf(r)
        t = store.get(tid)
        self.assertEqual(t["state"], "completed")
        self.assertTrue(t["diff"]["truncated"])
        self.assertTrue(t["diff"]["text"].rstrip().endswith("+nr 699"), "die neuesten Änderungen bleiben")
        self.assertLessEqual(len(t["diff"]["text"]), nt.MAX_DIFF)


class WegErzwingen(unittest.TestCase):
    """T10 (Auftrag 004): Coding-Aufgaben laufen nur mit gültigem Projekt und nur über das Coding-Gateway."""
    MIT, OHNE = "d_aaaaaaaaaaaa", "d_bbbbbbbbbbbb"      # Gerät mit und ohne Recht „coding“

    def aufbau(self, **kw):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        self.rechte = {self.MIT: {"coding": True}, self.OHNE: {}}
        self.store, self.fv, self.fc, self.r = neu([[{"event": "run.completed"}] for _ in range(6)],
                                                   [[{"event": "run.completed"}] for _ in range(6)], **kw)
        self.r.may_code = lambda source: ta.may_code(source, self.rechte.get)
        self.svc = ta.TasksService(self.store, self.r, device_info=self.rechte.get,
                                   project_known=ta._project_checker(get_project))
        app = FastAPI()
        app.router.routes[0:0] = ta.build_routes(lambda: self.svc)
        self.c = TestClient(app)

    def post(self, geraet=None, **mehr):
        _n[0] += 1
        body = {"title": "t", "prompt": "p", "idempotency_key": f"weg-{_n[0]}", **mehr}
        if geraet:
            return self.c.post("/internal/tasks", json=body, headers={"x-nuorb-device": geraet})
        return self.c.post("/api/tasks", json=body)

    def starts(self):
        return [len([c for c in f.calls if c[0] == "start"]) for f in (self.fv, self.fc) if f is not None]

    def test_ohne_oder_mit_ungueltigem_projekt_wird_nichts_angelegt(self):
        self.aufbau()
        for wer in (None, self.MIT):      # Panel (auch direkt, ohne WebUI) und Gerät mit Coding-Recht
            for body, status, code in (({}, 400, "project_required"), ({"kind": "coding"}, 400, "project_required"),
                                       ({"kind": "coding", "project": None}, 400, "project_required"),
                                       ({"kind": "coding", "project": ""}, 400, None), ({"project": "../x"}, 400, None),
                                       ({"project": ["x"]}, 400, None), ({"project": "p_00000000000000ff"}, 404, None),
                                       ({"project": P_ARCH}, 404, None), ({"kind": "shell"}, 400, None),
                                       ({"kind": ["coding"]}, 400, None), ({"kind": ""}, 400, None),
                                       ({"kind": "general", "project": P_SBX}, 400, None)):
                a = self.post(wer, **body)
                self.assertEqual(a.status_code, status, (wer, body, a.text))
                if code:
                    self.assertEqual(a.json().get("code"), code)
                    self.assertIn("Wähle zuerst ein Projekt", a.json()["detail"])
        lauf(self.r)
        self.assertEqual((self.store.list(), self.starts()), ([], [0, 0]))

    def test_geraet_ohne_recht_nur_allgemeine_aufgaben(self):
        self.aufbau()
        self.assertEqual(self.post(self.OHNE, project=P_SBX).status_code, 403)
        self.assertEqual(self.post(self.OHNE, kind="coding", project=P_SBX).status_code, 403)
        self.assertEqual(self.post(self.OHNE, kind="coding").json()["code"], "project_required")
        a = self.post(self.OHNE)      # ältere App ohne kind
        self.assertEqual((a.status_code, a.json()["task"]["kind"]), (200, "general"))
        lauf(self.r)
        self.assertEqual(self.starts(), [1, 0])

    def test_gueltiges_projekt_nur_coding_allgemein_nur_sprache(self):
        self.aufbau()
        coding = self.post(kind="coding", project=P_SBX).json()["task"]["id"]
        alt = self.post(project=P_SBX).json()["task"]["id"]      # ohne kind: Das Projekt sagt es schon
        allg = self.post(kind="general").json()["task"]["id"]
        lauf(self.r, 8)
        self.assertEqual([(self.store.get(x)["run_route"], self.store.get(x)["state"]) for x in (coding, alt, allg)],
                         [("coding", "completed"), ("coding", "completed"), ("voice", "completed")])
        self.assertEqual(self.starts(), [1, 2])
        for weg, body in (("continue", {"prompt": "x"}), ("fork", {"title": "f", "prompt": "x"})):
            a = self.c.post(f"/api/tasks/{allg}/{weg}", json=body)
            self.assertEqual((a.status_code, a.json()["task"]["kind"]), (200, "general"), a.text)
            lauf(self.r, 3)

    def test_ohne_coding_gateway_kein_ausweichen(self):
        for kw in ({"coding_on": False}, {"ready": lambda: False}):
            self.aufbau(**kw)
            tid = self.post(kind="coding", project=P_SBX).json()["task"]["id"]
            lauf(self.r)
            t = self.store.get(tid)
            self.assertEqual((t["state"], t["attempt"], t["run_route"], t["blocked"]), ("queued", 0, None, ta.CODING_NOT_SET))
            self.assertEqual(sum(self.starts()), 0)
        self.aufbau()
        tid = self.post(kind="coding", project=P_SBX).json()["task"]["id"]
        for grund in ("Dienst aus", RuntimeError("unlesbar")):
            with mock.patch.object(self.r, "coding_blocked", side_effect=[grund] * 9):
                lauf(self.r)
            self.assertEqual((self.store.get(tid)["state"], self.starts()), ("queued", [0, 0]))
        lauf(self.r)
        self.assertEqual((self.store.get(tid)["run_route"], self.starts()), ("coding", [0, 1]))

    def test_projekt_verschwindet_nach_dem_anlegen(self):
        self.aufbau()
        tid = self.post(project=P_SBX).json()["task"]["id"]
        for falsch in (mock.Mock(side_effect=KeyError("weg")), lambda pid: None,
                       lambda pid: {**PROJECTS[P_SBX], "archived": True}, lambda pid: PROJECTS[P_LOCAL],
                       lambda pid: {**PROJECTS[P_SBX], "path": "../x"}, None):
            with mock.patch.object(self.r, "project_get", falsch):
                lauf(self.r)
            t = self.store.get(tid)
            self.assertEqual((t["state"], bool(t["blocked"]), self.starts()), ("queued", True, [0, 0]), falsch)

    def test_recht_wird_vor_jedem_start_geprueft(self):
        self.aufbau()
        tid = self.post(self.MIT, project=P_SBX).json()["task"]["id"]
        for eintrag in ({}, {"coding": False}, {"coding": "true"}, None):      # entzogen, falscher Typ, entkoppelt
            self.rechte[self.MIT] = eintrag
            lauf(self.r)
            t = self.store.get(tid)
            self.assertEqual((t["state"], t["blocked"], self.starts()), ("queued", ta.NO_RIGHT, [0, 0]), eintrag)
        with mock.patch.object(self.r, "may_code", side_effect=ta.Unavailable("Liste kaputt")):
            lauf(self.r)
        self.assertEqual((self.store.get(tid)["state"], self.starts()), ("queued", [0, 0]))
        self.rechte[self.MIT] = {"coding": True}
        lauf(self.r)
        self.assertEqual((self.store.get(tid)["state"], self.starts()), ("completed", [0, 1]))
        self.assertEqual([ta.may_code(x, self.rechte.get) for x in ("admin", None, "", "runner", "device:unbekannt")],
                         [True, False, False, False, False])

    def test_alte_aufgaben_ohne_projekt(self):
        # Bis 8134692 stand bei jeder Aufgabe kind=coding, auch bei allgemeinen
        self.aufbau()
        with self.store.acting_as("admin"):
            tid = self.store.create("alt", "p", kind="coding").task["id"]
        lauf(self.r)
        t = self.store.get(tid)
        self.assertEqual((t["state"], t["blocked"], t["run_route"], self.starts()), ("queued", ta.NO_PROJECT, None, [0, 0]))
        self.assertEqual(self.c.post(f"/api/tasks/{tid}/cancel", json={}).json()["task"]["state"], "cancelled")
        for weg, body in (("continue", {"prompt": "x"}), ("fork", {"title": "f", "prompt": "x"})):
            a = self.c.post(f"/api/tasks/{tid}/{weg}", json=body)
            self.assertEqual((a.status_code, a.json().get("code")), (400, "project_required"), weg)
        self.assertEqual((len(self.store.list()), self.fv.calls, self.fc.calls), (1, [], []))

    def test_letzte_grenze_im_speicher(self):
        # Auch wer den Adapter direkt aufruft, bekommt nie den anderen Weg
        self.aufbau()
        for kind, project, falsch in (("coding", P_SBX, "voice"), ("coding", None, "voice"), ("general", None, "coding"),
                                      ("general", P_SBX, "voice"), ("shell", None, "voice")):
            tid = self.store.create("t", "p", kind=kind, project=project).task["id"]
            with self.assertRaises(nt.TaskError):
                self.r.adapter.start(tid, route=falsch)
            self.assertEqual((self.store.get(tid)["state"], self.starts()), ("queued", [0, 0]), (kind, project))


class Konfiguration(unittest.TestCase):
    def _conf(self, data, key_text=None, key_name="coding.env"):
        _n[0] += 1
        d = T / f"conf{_n[0]}"
        d.mkdir()
        if key_text is not None:
            (d / key_name).write_text(key_text)
        data = {k: (v.replace("@", str(d)) if isinstance(v, str) else v) for k, v in data.items()}
        (d / "tasks.json").write_text(json.dumps(data))
        return d

    def test_ohne_eintrag_kein_coding_gateway(self):
        cfg = ta.load_config(self._conf({}))
        self.assertEqual((cfg["coding_gateway_url"], cfg["coding_key_file"]), (None, None))
        t, ready = ta.coding_transport(cfg)
        self.assertIsNone(t)
        self.assertFalse(ready())
        self.assertEqual(ta.load_config(T / "gibt-es-nicht")["default_budget"], nt.DEFAULT_BUDGET)

    def test_mit_url_und_schluesseldatei(self):
        d = self._conf({"coding_gateway_url": "http://127.0.0.1:19643/", "coding_key_file": "@/coding.env",
                        "default_budget": {"max_tokens": 9}},
                       "# Coding-Profil\nAPI_SERVER_ENABLED=true\nAPI_SERVER_KEY=abcdefghijklmnop1234\n")
        cfg = ta.load_config(d)
        self.assertEqual((cfg["coding_gateway_url"], cfg["default_budget"]["max_tokens"]), ("http://127.0.0.1:19643", 9))
        t, ready = ta.coding_transport(cfg)
        self.assertTrue(ready())
        self.assertEqual(t.base, "http://127.0.0.1:19643")
        self.assertEqual(t.key(), "abcdefghijklmnop1234")

    def test_schluessel_als_einzelne_zeile_und_ungueltige(self):
        d = self._conf({}, "nur-der-schluessel-0123456789\n", "k1")
        self.assertEqual(ta.read_key_file(str(d / "k1")), "nur-der-schluessel-0123456789")
        (d / "k2").write_text("kurz\n")
        self.assertEqual(ta.read_key_file(str(d / "k2")), "", "unter 16 Zeichen startet Hermes nicht")
        (d / "k3").write_text("API_SERVER_KEY=\n")
        self.assertEqual(ta.read_key_file(str(d / "k3")), "")
        os.symlink(d / "k1", d / "k4")
        self.assertEqual(ta.read_key_file(str(d / "k4")), "", "Symlink wird nicht gefolgt")
        self.assertEqual(ta.read_key_file("relativ/pfad"), "")
        self.assertEqual(ta.read_key_file(None), "")

    @unittest.skipIf(os.geteuid() == 0, "root darf jeden Ordner lesen, siehe nächster Test")
    def test_schluessel_hinter_nur_durchgehbarem_ordner(self):
        # Auftrag 003: /opt/coding ist 0711 (durchgehen ja, auflisten nein). Der Schlüssel dahinter muss lesbar sein.
        _n[0] += 1
        base = T / f"durch{_n[0]}"
        gw = base / "gateway"
        gw.mkdir(parents=True)
        (gw / "api.key").write_text("API_SERVER_KEY=abcdefghijklmnop1234\n")
        os.symlink(gw, base / "umweg")
        base.chmod(0o111)
        self.addCleanup(base.chmod, 0o700)
        with self.assertRaises(PermissionError):
            os.listdir(base)
        self.assertEqual(ta.read_key_file(str(gw / "api.key")), "abcdefghijklmnop1234")
        self.assertEqual(ta.read_key_file(str(base / "umweg/api.key")), "", "auch beim Durchgehen keinem Symlink folgen")
        self.assertEqual(ta.read_key_file(str(gw / "api.key/x")), "", "eine Datei ist kein Ordner")
        gw.chmod(0o600)   # ohne Durchgehrecht gibt es auch keinen Schlüssel
        self.addCleanup(gw.chmod, 0o700)
        self.assertEqual(ta.read_key_file(str(gw / "api.key")), "")

    @unittest.skipUnless(os.geteuid() == 0, "braucht root (läuft im Image)")
    def test_schluessel_mit_echten_benutzern(self):
        # Wie prepare(): root 0711 / root:nuorb 0750 / root:nuorb 0640. Nur die Gruppe nuorb kommt an den Schlüssel.
        import tempfile
        nuorb_g, fremd = 54321, 54322
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            base.chmod(0o711)
            gw = base / "gateway"
            gw.mkdir()
            os.chown(gw, 0, nuorb_g)
            gw.chmod(0o750)
            key = gw / "api.key"
            key.write_text("API_SERVER_KEY=abcdefghijklmnop1234\n")
            os.chown(key, 0, nuorb_g)
            key.chmod(0o640)

            def als(uid: int, gid: int) -> int:
                pid = os.fork()
                if pid == 0:
                    code = 9
                    try:
                        os.setgroups([])
                        os.setgid(gid)
                        os.setuid(uid)
                        code = 0 if ta.read_key_file(str(key)) == "abcdefghijklmnop1234" else 1
                    finally:
                        os._exit(code)
                return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
            self.assertEqual(als(54320, nuorb_g), 0, "der Panel-Benutzer liest den Schlüssel")
            self.assertEqual(als(fremd, fremd), 1, "hermes, hermescode und andere nicht")

    def test_overlay_bringt_den_coding_weg_mit(self):
        # Auftrag 003: niemand schreibt tasks.json. Mit aktivem Overlay gilt der Weg, den prepare() anlegt.
        import nuorb_coding as nc
        soll = (f"http://127.0.0.1:{nc.PORT}", nc.KEY_FILE)

        def weg(d):
            cfg = ta.load_config(d)
            return cfg["coding_gateway_url"], cfg["coding_key_file"]
        leer = T / "conf-ohne-tasks-json"
        leer.mkdir()
        with mock.patch.object(nc, "enabled", return_value=True):
            self.assertEqual(weg(leer), soll)
            self.assertEqual(weg(self._conf({"notify_titles": False})), soll)
            self.assertEqual(weg(self._conf({"coding_gateway_url": None})), (None, None), "ausdrücklich aus")
            self.assertEqual(weg(self._conf({"coding_gateway_url": "http://127.0.0.1:19643"})),
                             ("http://127.0.0.1:19643", None), "Eigenes nie mit Vorgaben mischen")
            kaputt = self._conf({})
            (kaputt / "tasks.json").write_text("{kaputt")
            self.assertEqual(weg(kaputt), (None, None), "unlesbar: Coding bleibt aus")
            t, _ = ta.coding_transport(ta.load_config(leer))
            self.assertTrue(callable(t.listener_check) and callable(t.peer_check), "beide Prüfungen bleiben an")
        with mock.patch.object(nc, "enabled", return_value=False):
            self.assertEqual(weg(leer), (None, None), "ohne Overlay kein Coding")

    def test_gateway_lauscht_noch_nicht_dann_wartet_die_aufgabe(self):
        # Auftrag 003: kurz nach dem Start lauscht noch niemand. Die Aufgabe wartet und läuft danach von selbst an.
        grund = ["nothing listens, key not sent"]
        _n[0] += 1
        d = T / f"wartet{_n[0]}"
        d.mkdir()
        fc = nt.FakeTransport([[{"event": "run.completed"}]])
        fc.port, fc.listener_check = 8643, lambda port: grund[0] if port == 8643 else "falscher Port"
        store = nt.TaskStore(d / "tasks")
        r = ta.TaskRunner(store, nt.FakeTransport(), coding_transport=fc, project_get=get_project,
                          coding_ready=lambda: True, coding_blocked=ta.coding_wait_reason(fc, str(d / "keine-marke")))
        r.start(thread=False)
        tid = store.create("t", "p", project=P_SBX).task["id"]
        for _ in range(2):
            lauf(r)
            t = store.get(tid)
            self.assertEqual((t["state"], t["attempt"], fc.calls), ("queued", 0, []))
            self.assertIn("nothing listens", t["blocked"])
        grund[0] = "is held by uid 10000, expected 10020: key not sent"
        lauf(r)
        self.assertEqual((store.get(tid)["state"], fc.calls), ("queued", []), "fremder Lauscher: kein Start")
        grund[0] = None
        lauf(r)
        self.assertEqual(len([c for c in fc.calls if c[0] == "start"]), 1)
        self.assertEqual(store.get(tid)["state"], "completed")
        marke = d / "marke"
        marke.write_text("kein Proxy-Token")
        self.assertEqual(ta.coding_wait_reason(fc, str(marke))(), "kein Proxy-Token", "die Marke des Dienstes gilt weiter")
        self.assertIsNone(ta.coding_wait_reason(None, str(d / "keine-marke"))())

    def test_lauscher_wird_vor_jedem_schluessel_geprueft(self):
        # Review Gate D G2: der Transport zum Coding-Gateway hat immer eine Lauscherprüfung (Besitzer hermescode)
        d = self._conf({"coding_gateway_url": "http://127.0.0.1:19643", "coding_key_file": "@/k"},
                       "API_SERVER_KEY=abcdefghijklmnop1234\n", "k")
        t, _ = ta.coding_transport(ta.load_config(d))
        self.assertTrue(callable(t.listener_check))
        self.assertEqual(t.port, 19643)
        tcp = d / "tcp"
        tcp.write_text("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid\n"
                       "   0: 0100007F:4CBB 00000000:0000 0A 00000000:00000000 00:00000000 00000000 10000 0 1\n")
        files = (str(tcp), str(d / "kein-tcp6"))
        import pwd
        me = pwd.getpwuid(os.getuid()).pw_name
        self.assertIn("is held by uid 10000", ta.coding_listener_check(me, files)(19643))
        self.assertIn("expected owner unknown", ta.coding_listener_check("gibt-es-nicht-xyz", files)(19643))
        self.assertIn("nothing listens", ta.coding_listener_check(me, files)(19644))
        if os.getuid() == 10000:
            self.skipTest("Testbenutzer hat zufällig uid 10000")
        # Aufbau mit fremdem Lauscher: start_run scheitert vor dem Senden (kein Netzaufruf, die Prüfung lehnt ab)
        t2, _ = ta.coding_transport(ta.load_config(d), listener_check=ta.coding_listener_check(me, files))
        with self.assertRaises(nt.TransportError) as cm:
            t2.start_run({"input": "x"}, "k1")
        self.assertIn("Schlüssel nicht gesendet", str(cm.exception))

    def test_gegenstelle_wird_vor_jedem_schluessel_geprueft(self):
        # Review Welle 3 W9: auch wenn die Vorprüfung frei meldet, entscheidet die Gegenstelle der Verbindung
        import pwd
        import socket
        import threading
        d = self._conf({}, "API_SERVER_KEY=abcdefghijklmnop1234\n", "k")
        me = pwd.getpwuid(os.getuid()).pw_name
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            cfg = {"coding_gateway_url": f"http://127.0.0.1:{s.getsockname()[1]}", "coding_key_file": str(d / "k")}
            self.assertTrue(callable(ta.coding_transport(cfg)[0].peer_check))
            gelesen: list = []

            def annehmen():
                c = s.accept()[0]
                with c:
                    c.settimeout(5)
                    gelesen.append(c.recv(4096))
            th = threading.Thread(target=annehmen)
            th.start()
            t, _ = ta.coding_transport(cfg, listener_check=lambda p: None,
                                       peer_check=ta.coding_peer_check("gibt-es-nicht-xyz"))
            with self.assertRaises(nt.TransportError) as cm:
                t.start_run({"input": "x"}, "k1")
            th.join()
            self.assertIn("Schlüssel nicht gesendet", str(cm.exception))
            self.assertIn("expected owner unknown", str(cm.exception))
            self.assertEqual(gelesen, [b""], "die Verbindung endet, ohne dass ein Byte gesendet wurde")
            if os.path.exists("/proc/net/tcp"):
                with socket.create_connection(s.getsockname()) as c, s.accept()[0]:
                    self.assertIsNone(ta.coding_peer_check(me)(c))

    def test_fremde_adresse_abgelehnt(self):
        cfg = ta.load_config(self._conf({"coding_gateway_url": "http://192.168.1.50:8643", "coding_key_file": "/x"}))
        t, ready = ta.coding_transport(cfg)
        self.assertIsNone(t)
        self.assertFalse(ready())


class GatewayGesperrt(unittest.TestCase):
    """PK2-Proxy: Startet das Coding-Gateway nicht (z. B. kein Proxy-Token), bleibt die Aufgabe queued mit dem Grund
    aus der Marke /run/nuorb/coding-blocked, nie über das Sprach-Gateway."""

    def test_grund_aus_der_marke(self):
        _n[0] += 1
        d = T / f"b{_n[0]}"
        d.mkdir()
        store = nt.TaskStore(d / "tasks")
        fv, fc = nt.FakeTransport([[{"event": "run.completed"}]]), nt.FakeTransport([[{"event": "run.completed"}]])
        mark = d / "coding-blocked"
        mark.write_text("[nuorb-coding] NOT starting the coding gateway: no LLM proxy token for the coding gateway\n")
        r = ta.TaskRunner(store, fv, coding_transport=fc, project_get=get_project, coding_ready=lambda: True,
                          coding_blocked=lambda: ta.coding_block_reason(str(mark)))
        r.start(thread=False)
        tid = store.create("t", "p", project=P_SBX).task["id"]
        lauf(r)
        t = store.get(tid)
        self.assertEqual(t["state"], "queued")
        self.assertIn("no LLM proxy token", t["blocked"])
        self.assertEqual((fv.calls, fc.calls), ([], []))
        mark.unlink()
        lauf(r)
        self.assertNotEqual(store.get(tid)["state"], "queued")        # ohne Marke läuft sie an
        self.assertIsNone(ta.coding_block_reason(str(d / "fehlt")))


if __name__ == "__main__":
    unittest.main()
