"""Security-Review Bündel B1: Ein Gerät lädt nie eine Hermes-Sitzung mit fremdem Verlauf (nuorb_tasks._guard_sessions)."""
from __future__ import annotations

import json
import sys
import threading
import unittest
from unittest import mock

from fastapi import FastAPI
from starlette.testclient import TestClient

from _lade import APP, lade, temp_ordner

T = temp_ordner("tasks-besitz")
sys.path.insert(0, str(APP))
nt = lade("nuorb_tasks", APP / "nuorb_tasks.py", {})
ta = lade("tasks_api", APP / "tasks_api.py", {})
A, B = "d_aaaaaaaaaaaa", "d_bbbbbbbbbbbb"
GEHEIM = "Nur für den Admin"
_n = [0]


class Besitz(unittest.TestCase):
    def setUp(self):
        _n[0] += 1
        d = T / f"r{_n[0]}"
        d.mkdir()
        self.store = nt.TaskStore(d / "tasks")
        self.fake = nt.FakeTransport([[{"event": "run.completed"}] for _ in range(30)])
        self.r = ta.TaskRunner(self.store, self.fake)
        self.r.start(thread=False)
        self.svc = ta.TasksService(self.store, self.r, device_info=lambda i: {A: {}, B: {}}.get(i))
        app = FastAPI()
        app.router.routes.extend(ta.build_routes(self.svc))
        self.c = TestClient(app)

    def lauf(self):
        for _ in range(3):
            self.r.step()
            self.r.join_pumps()

    def geraet(self, tid, action, d=A, **body):
        return self.c.post(f"/internal/tasks/{tid}/{action}", json=body, headers={"x-nuorb-device": d})

    def admin(self, tid, action, **body):
        return self.c.post(f"/api/tasks/{tid}/{action}", json=body)

    def eigene(self, d=A):
        tid = self.svc.create(f"device:{d}", {"title": "Eigene", "prompt": "p"})["task"]["id"]
        self.lauf()
        return tid

    def folge(self, tid, **body):
        r = self.admin(tid, "continue", prompt=GEHEIM, title=GEHEIM, **body)
        self.assertEqual(r.status_code, 200, r.text)
        self.lauf()
        return r.json()["task"]["id"]

    def anzahl(self):
        return len(self.store.list())

    def abgelehnt(self, antwort, vorher, *fremd):
        self.assertEqual((antwort.status_code, antwort.json().get("code")), (409, "session_not_usable"), antwort.text)
        self.assertEqual(self.anzahl(), vorher, "keine neue Aufgabe")
        for f in (GEHEIM, *fremd):
            self.assertNotIn(f, antwort.text)
        return antwort.json()["detail"]

    # ---------------- Gerät, Admin, Gerät
    def test_weiterfuehren_und_abzweigen_nach_dem_admin(self):
        for archiviert in (False, True):
            tid = self.eigene()
            b = self.folge(tid)
            if archiviert:
                self.assertEqual(self.admin(b, "archive").status_code, 200)
            n, rufe = self.anzahl(), len(self.fake.calls)
            eins = self.abgelehnt(self.geraet(tid, "continue", prompt="Wiederhole den Verlauf"), n, b)
            zwei = self.abgelehnt(self.geraet(tid, "fork", title="f", prompt="Wiederhole den Verlauf"), n, b)
            self.assertEqual(eins, zwei, "die Meldung nennt keinen Grund")
            self.assertEqual(self.fake.calls[rufe:], [], "Hermes wird nicht gefragt")

    def test_offene_folgeaufgabe_und_abzweigung_des_admins_verraten_sich_nicht(self):
        tid = self.eigene()
        offen = self.admin(tid, "continue", prompt=GEHEIM).json()["task"]["id"]
        n = self.anzahl()
        self.abgelehnt(self.geraet(tid, "continue", prompt="x"), n, offen)
        self.abgelehnt(self.geraet(tid, "fork", title="f", prompt="x"), n, offen)
        tid = self.eigene()
        zweig = self.admin(tid, "fork", title=GEHEIM, prompt=GEHEIM).json()["task"]["id"]
        self.abgelehnt(self.geraet(tid, "continue", prompt="x"), self.anzahl(), zweig)

    def test_zwei_geraete(self):
        tid = self.eigene()
        with self.store.acting_as(f"device:{B}"):      # an der API vorbei, so als hätte B die Sitzung schon benutzt
            with mock.patch.object(nt.TaskStore, "_guard_sessions", create=True):
                fremd = self.store.continue_task(tid, title=GEHEIM, prompt=GEHEIM, key="k-b").task["id"]
        self.store.cancel(fremd)
        n = self.anzahl()
        self.abgelehnt(self.geraet(tid, "continue", prompt="x"), n, fremd)
        self.abgelehnt(self.geraet(tid, "fork", title="f", prompt="x"), n, fremd)
        self.assertEqual(self.geraet(tid, "continue", d=B, prompt="x").json()["code"], "task_not_found")

    def test_eigene_kette_und_admin_bleiben_erlaubt(self):
        tid = self.eigene()
        self.assertEqual(self.geraet(tid, "continue", prompt="x").status_code, 200)
        self.lauf()
        f = self.geraet(tid, "fork", title="f", prompt="x")
        self.assertEqual(f.status_code, 200, f.text)
        self.lauf()
        g = self.geraet(f.json()["task"]["id"], "fork", title="g", prompt="x")
        self.assertEqual(g.status_code, 200, "Abzweigung einer Abzweigung, alles eigenes")
        tid = self.eigene()
        b = self.folge(tid)
        self.assertEqual(self.admin(b, "continue", prompt="x").status_code, 200)
        self.lauf()
        self.assertEqual(self.admin(tid, "fork", title="f", prompt="x").status_code, 200)

    def test_abzweigung_einer_abzweigung_mit_fremder_wurzel(self):
        tid = self.eigene()
        f = self.geraet(tid, "fork", title="f", prompt="x").json()["task"]["id"]
        self.lauf()
        with self.store.acting_as("admin"):      # fremder Verlauf in der Wurzel
            self.store.create(GEHEIM, GEHEIM, session_id=self.store.get(tid)["session_id"])
        n = self.anzahl()
        self.abgelehnt(self.geraet(f, "continue", prompt="x"), n)
        self.abgelehnt(self.geraet(f, "fork", title="g", prompt="x"), n)

    # ---------------- gesperrt, Quarantäne
    def test_gesperrte_aufgabe_derselben_oder_unbekannter_sitzung(self):
        tid = self.eigene()
        b = self.folge(tid)
        (self.store.root / b / "state.json").write_bytes(b"{")
        n = self.anzahl()
        self.abgelehnt(self.geraet(tid, "continue", prompt="x"), n, b)
        self.abgelehnt(self.geraet(tid, "fork", title="f", prompt="x"), n, b)
        with self.assertRaises(nt.TaskLocked):
            self.store.get(b)
        self.svc.command("admin", b, "quarantine", {"confirm": True})
        n = self.anzahl()
        self.abgelehnt(self.geraet(tid, "continue", prompt="x"), n, b)
        self.abgelehnt(self.geraet(tid, "fork", title="f", prompt="x"), n, b)

    def test_gesperrte_aufgabe_sicher_anderer_sitzung_stoert_nicht(self):
        tid = self.eigene()
        fremd = self.svc.create("admin", {"title": GEHEIM, "prompt": "p", "kind": "general"})["task"]["id"]
        self.lauf()
        p = self.store.root / fremd / "state.json"
        d = json.loads(p.read_text())
        d["task"]["title"] = "anders"      # gesperrt, aber Protokollanfang und Abbild nennen dieselbe Sitzung
        p.write_text(json.dumps(d))
        with self.assertRaises(nt.TaskLocked):
            self.store.get(fremd)
        self.assertEqual(self.geraet(tid, "continue", prompt="x").status_code, 200)
        self.lauf()
        p.chmod(0o666)      # von anderen beschreibbar: die Angabe zählt nicht mehr
        self.abgelehnt(self.geraet(tid, "continue", prompt="x"), self.anzahl(), fremd)

    # ---------------- gleicher Schlüssel
    def test_gleicher_schluessel_gibt_nie_die_fremde_aufgabe(self):
        tid = self.eigene()
        body = {"title": GEHEIM, "prompt": GEHEIM, "idempotency_key": "gleich"}
        b = self.admin(tid, "continue", **body).json()["task"]["id"]
        self.lauf()
        n = self.anzahl()
        a = self.geraet(tid, "continue", **body)
        self.assertEqual((a.status_code, b in a.text, self.anzahl()), (409, False, n), a.text)

    def test_gleicher_schluessel_beim_anlegen(self):
        body = {"title": GEHEIM, "prompt": GEHEIM, "kind": "general", "idempotency_key": "gleich"}
        fremd = self.c.post("/api/tasks", json=body).json()["task"]["id"]
        kopf = {"x-nuorb-device": A}
        a = self.c.post("/internal/tasks", json=body, headers=kopf)
        anders = self.c.post("/internal/tasks", json={**body, "prompt": "x"}, headers=kopf)
        self.assertEqual((a.status_code, a.json(), fremd in a.text), (409, anders.json(), False))
        eigen = {**body, "idempotency_key": "eigen"}
        eins = self.c.post("/internal/tasks", json=eigen, headers=kopf).json()
        self.assertEqual(self.c.post("/internal/tasks", json=eigen, headers=kopf).json()["task"]["id"], eins["task"]["id"])

    def test_gleicher_schluessel_beim_abzweigen(self):
        tid = self.eigene()
        body = {"title": "f", "prompt": "x", "idempotency_key": "gleich"}
        zweig = self.admin(tid, "fork", **body).json()["task"]
        self.lauf()
        a = self.geraet(tid, "fork", **body)
        self.assertEqual(a.status_code, 409, a.text)
        for wert in (zweig["id"], zweig["session_id"]):
            self.assertNotIn(wert, a.text)

    def test_wiederholtes_abzweigen_kopiert_nicht_noch_einmal(self):
        tid = self.eigene()
        body = {"title": "f", "prompt": "x", "idempotency_key": "f1"}
        eins = self.geraet(tid, "fork", **body).json()["task"]
        self.fake.hermes_sessions.pop(eins["session_id"])      # bei Hermes gelöscht, Quelle könnte gewachsen sein
        zwei = self.geraet(tid, "fork", **body).json()
        self.assertEqual((zwei["replayed"], zwei["task"]["id"]), (True, eins["id"]))
        self.assertEqual(len([x for x in self.fake.calls if x[0] == "fork"]), 1)

    def test_titel_bei_hermes_eindeutig_und_kurz(self):
        # Hermes: jeder Titel nur einmal, höchstens 100 Zeichen, gesetzt erst nach dem Kopieren (danach 400)
        tid, echt, titel = self.eigene(), self.fake.fork_session, []

        def streng(quelle, neu, name):
            if name in titel or len(name) > 100:
                raise nt.TransportError("invalid_title", status=400)
            titel.append(name)
            return echt(quelle, neu, name)
        self.fake.fork_session = streng
        for key, t in (("a", "gleich"), ("b", "gleich"), ("c", "x" * 200)):
            r = self.admin(tid, "fork", title=t, prompt="x", idempotency_key=key)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["task"]["title"], t, "der Aufgabentitel bleibt")
        self.assertEqual(len(set(titel)), 3)

    # ---------------- Wettlauf
    def test_admin_fuehrt_waehrend_des_kopierens_weiter(self):
        tid = self.eigene()
        echt = self.fake.fork_session

        def kopie(*a):
            with self.store.acting_as("admin"):
                self.store.continue_task(tid, title=GEHEIM, prompt=GEHEIM, key="dazwischen")
            return echt(*a)
        self.fake.fork_session = kopie
        a = self.geraet(tid, "fork", title="f", prompt="x", idempotency_key="f1")
        self.assertEqual((a.status_code, a.json().get("code")), (409, "session_not_usable"))
        self.assertEqual(self.anzahl(), 2, "nur Quelle und Folgeaufgabe des Admins")
        self.fake.fork_session = echt
        self.abgelehnt(self.geraet(tid, "fork", title="f", prompt="x", idempotency_key="f1"), 2)

    def test_admin_und_geraet_gleichzeitig(self):
        for _ in range(8):
            tid = self.eigene()
            start, ergebnis = threading.Barrier(2), {}

            def los(quelle, tid=tid, start=start, ergebnis=ergebnis):
                start.wait()
                try:
                    ergebnis[quelle] = self.svc.command(quelle, tid, "continue", {"prompt": "x"})["task"]["id"]
                except nt.TaskError as exc:
                    ergebnis[quelle] = exc
            self.svc.limits["create_per_hour_device"] = 0
            ts = [threading.Thread(target=los, args=(q,)) for q in ("admin", f"device:{A}")]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual(sum(isinstance(v, str) for v in ergebnis.values()), 1, ergebnis)
            for v in ergebnis.values():
                if isinstance(v, str):
                    self.store.cancel(v)

    # ---------------- fortsetzen, starten, anweisen, antworten
    def gemischt(self):
        """Offene Folgeaufgabe des Geräts, danach eine Admin-Aufgabe in derselben Sitzung (sonst nicht erreichbar)."""
        tid = self.eigene()
        a2 = self.geraet(tid, "continue", prompt="x").json()["task"]["id"]
        with self.store.acting_as("admin"):
            fremd = self.store.create(GEHEIM, GEHEIM, session_id=self.store.get(tid)["session_id"]).task["id"]
        self.store.cancel(fremd)
        return a2

    def test_kein_start_und_kein_fortsetzen(self):
        a2 = self.gemischt()
        n = len([x for x in self.fake.calls if x[0] == "start"])
        self.lauf()
        t = self.store.get(a2)
        self.assertEqual((t["state"], bool(t["blocked"])), ("queued", True))
        self.assertEqual(len([x for x in self.fake.calls if x[0] == "start"]), n, "kein Lauf bei Hermes")
        self.store.pause(a2)
        self.abgelehnt(self.geraet(a2, "resume"), self.anzahl())
        self.assertEqual(self.admin(a2, "resume").status_code, 409, "auch der Admin: das Ergebnis sähe das Gerät")
        self.assertEqual(self.admin(a2, "cancel").status_code, 200)

    def test_keine_anweisung_und_keine_antwort(self):
        for frage in (False, True):
            self.fake.scripts[0:0] = [[{"event": "run.completed"}],
                                      [{"event": "clarify.request", "request_id": "q", "question": "?"}] if frage else
                                      [{"event": "tool.started", "tool": "x", "tool_call_id": "c"}]]
            tid = self.eigene()
            a2 = self.geraet(tid, "continue", prompt="x").json()["task"]["id"]
            self.lauf()
            with self.store.acting_as("admin"):
                self.store.create(GEHEIM, GEHEIM, session_id=self.store.get(tid)["session_id"])
            r = self.geraet(a2, "answer", answer="ja", request_id="q") if frage else self.geraet(a2, "steer", text="x")
            self.assertEqual((r.status_code, r.json().get("code")), (409, "session_not_usable"), r.text)
            self.assertFalse([x for x in self.fake.calls if x[0] in ("steer", "clarify")])
            self.store.cancel(a2)
            for t in self.store.list():
                if t["state"] == "queued":
                    self.store.cancel(t["id"])

    def test_gesperrte_fremde_aufgabe_stoppt_neue_auftraege_nicht(self):
        fremd = self.svc.create("admin", {"title": "x", "prompt": "p", "kind": "general"})["task"]["id"]
        (self.store.root / fremd / "state.json").write_bytes(b"{")
        tid = self.eigene()
        self.assertEqual(self.store.get(tid)["state"], "completed")

    # ---------------- Gegenrichtung
    def test_nachgereichter_diff_nimmt_nichts_aus_gemischter_sitzung(self):
        self.fake.scripts[0:0] = [[{"event": "tool.started", "tool": "patch", "tool_call_id": "call_1", "preview": "a"},
                                   {"event": "tool.completed", "tool": "patch", "tool_call_id": "call_1",
                                    "preview": "{\"gekuerzt"}]]
        tid = self.eigene()
        sid = self.store.get(tid)["session_id"]
        self.assertTrue(self.store.get(tid)["diff"]["pending"])
        self.store.cancel(tid)
        self.assertEqual(self.admin(tid, "continue", prompt=GEHEIM, acknowledge_unknown=True).status_code, 409, "Run aktiv")
        self.store.record(tid, [{"type": "run.ended", "data": {"status": "cancelled"}}])
        self.assertEqual(self.admin(tid, "continue", prompt=GEHEIM, acknowledge_unknown=True).status_code, 200)
        self.fake.sessions[sid] = [{"role": "tool", "tool_call_id": "call_1",
                                    "content": json.dumps({"success": True, "diff": f"+{GEHEIM}\n"})}]
        t = self.r.adapter.fill_pending_diffs(tid)
        self.assertNotIn(GEHEIM, t["diff"]["text"])
        self.assertTrue(t["diff"]["incomplete"])
        self.assertNotIn(GEHEIM, self.c.get(f"/internal/tasks/{tid}", headers={"x-nuorb-device": A}).text)

    def test_eigene_sitzungs_id_beim_anlegen_zaehlt_nicht(self):
        ziel = self.svc.create("admin", {"title": "x", "prompt": "p", "kind": "general"})["task"]["session_id"]
        for feld in ("session_id", "session", "guard", "also"):
            t = self.c.post("/internal/tasks", json={"title": "t", "prompt": "p", feld: ziel},
                            headers={"x-nuorb-device": B}).json()["task"]
            self.assertNotEqual(t["session_id"], ziel)
        with self.store.acting_as(f"device:{A}"), self.assertRaises(nt.InvalidTransition):
            self.store.create("t", "p", session_id=ziel, key="neu")
        self.assertFalse(self.store.key_known("neu"), "eine Ablehnung hinterlässt keinen Schlüssel")

    # ---------------- B6: nichts über verknüpfte Aufgaben anderer
    def sicht(self, tid, d=A):
        kopf = {"x-nuorb-device": d}
        holen = lambda weg: self.c.get(f"/internal/tasks{weg}", headers=kopf).json()
        feed = holen("/feed")
        for t in feed["tasks"]:
            t.pop("seq")      # die Zeilennummer im eigenen Protokoll steigt mit, siehe Bericht zu B6
        feed.pop("cursor")
        return {"detail": holen(f"/{tid}"), "report": holen(f"/{tid}/report"), "list": holen("?archived=all"),
                "feed": feed}

    def test_geraet_sieht_keinen_unterschied(self):
        for tun in ("continue", "fork"):
            tid = self.eigene()
            self.fake.hermes_sessions[self.store.get(tid)["session_id"]].update(title="eigen", message_count=2)
            vorher = self.sicht(tid)
            neu = self.admin(tid, tun, title=GEHEIM, prompt=GEHEIM).json()["task"]
            self.lauf()
            nachher = self.sicht(tid)
            self.assertEqual(nachher, vorher, tun)
            self.assertNotIn(neu["id"], json.dumps(nachher))
            # der Admin sieht die Verknüpfung weiter
            self.assertIn(neu["id"], self.c.get(f"/api/tasks/{tid}").text)

    def test_sitzungen_ohne_fremde_aufgaben_und_werte(self):
        for tun in ("continue", "fork"):
            tid = self.eigene()
            sid = self.store.get(tid)["session_id"]
            kopf = {"x-nuorb-device": A}
            self.fake.hermes_sessions[sid].update(title="eigen", message_count=2)
            eigen = self.c.get(f"/internal/tasks/{tid}/sessions", headers=kopf).json()["sessions"]
            self.assertEqual((eigen[0]["status"], eigen[0]["session"]["title"]), ("ok", "eigen"))
            neu = self.admin(tid, tun, title=GEHEIM, prompt=GEHEIM).json()["task"]
            self.lauf()
            self.fake.hermes_sessions[sid].update(title=GEHEIM, message_count=99, last_active=123)
            self.assertEqual(self.c.get(f"/internal/tasks/{tid}/sessions", headers=kopf).json()["sessions"],
                             [{"id": sid, "relation": "own", "task": tid, "status": "unknown"}], tun)
            self.assertIn(GEHEIM, self.c.get(f"/api/tasks/{tid}/sessions").text, "Admin sieht alles")
            self.assertIn(neu["session_id"], (sid, self.admin_sitzungen(tid)[-1]["id"]))

    def admin_sitzungen(self, tid):
        return self.c.get(f"/api/tasks/{tid}/sessions").json()["sessions"]

    def test_eigene_verknuepfungen_bleiben_sichtbar(self):
        tid = self.eigene()
        f = self.geraet(tid, "fork", title="f", prompt="x").json()["task"]
        self.lauf()
        kopf = {"x-nuorb-device": A}
        self.assertEqual(self.c.get(f"/internal/tasks/{tid}", headers=kopf).json()["task"]["forks"], [f["id"]])
        self.assertEqual(f["forked_from"]["task"], tid)
        rows = self.c.get(f"/internal/tasks/{f['id']}/sessions", headers=kopf).json()["sessions"]
        self.assertEqual([(x["relation"], x["status"]) for x in rows], [("own", "ok"), ("parent", "ok")])
        zwei = self.eigene()
        g = self.geraet(zwei, "continue", prompt="x").json()
        self.assertEqual((g["task"]["continued_from"]["task"],
                          self.c.get(f"/internal/tasks/{zwei}/report", headers=kopf).json()["report"]["next"]["continued_by"]),
                         (zwei, [g["task"]["id"]]))

    def test_zeit_bleibt_auch_nach_neuem_laden(self):
        tid = self.eigene()
        vorher = self.store.get(tid)["updated_at"]
        self.folge(tid)
        self.assertEqual(nt.TaskStore(self.store.root).get(tid)["updated_at"], vorher)
        self.assertTrue(self.store.verify_chain(tid)["ok"])


if __name__ == "__main__":
    unittest.main()
