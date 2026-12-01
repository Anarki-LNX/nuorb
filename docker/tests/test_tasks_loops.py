"""M32-06: unproduktive Schleifen (nuorb_task_loops.py, Anbindung in nuorb_tasks.py). Die Ereignisse haben genau die
Felder, die Hermes v0.23.4 liefert: mit Session-Authority tool_call_id, aber nie ein Ergebnis in tool.completed.
Dazu: alte Aufgabendateien (vor M32-06) bleiben lesbar."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest

from _lade import APP, HIER, lade, temp_ordner

T = temp_ordner("tasks-loops")
sys.path.insert(0, str(APP))
nt = lade("nuorb_tasks", APP / "nuorb_tasks.py", {})
for _name in ("nuorb_task_feed", "nuorb_task_report"):      # an dieses nuorb_tasks gebunden
    lade(_name, APP / f"{_name}.py", {})
ta = lade("tasks_api", APP / "tasks_api.py", {})
lo = nt.loops
KLEIN = {"repeat_warn": 3, "repeat_pause": 5, "error_warn": 3, "error_pause": 5, "stale_warn": 10, "stale_pause": 20}
_n = [0]


class Lauf:
    """Aufgabe mit einem Run, dazu die Sitzungsnachrichten so, wie Hermes sie bei jedem Aufruf speichert."""

    def __init__(self, limits=None, ids=True):
        _n[0] += 1
        self.root = T / f"r{_n[0]}" / "tasks"
        self.root.parent.mkdir()
        self.store = nt.TaskStore(self.root)
        self.fake = nt.FakeTransport()
        self.ad = nt.HermesRunsAdapter(self.store, self.fake, loop_limits=KLEIN if limits is None else limits)
        self.tid = self.store.create("t", "p", budget={"max_tool_calls": 5000}).task["id"]
        self.ad.start(self.tid)
        self.seq, self.k, self.ids = 0, 0, ids
        self.msgs = self.fake.sessions.setdefault(self.store.get(self.tid)["session_id"], [])

    def ev(self, **ev):
        self.ad.handle_event(self.tid, {"run_id": self.task["run_id"], "seq": self.seq, **ev})
        self.seq += 1

    def ruf(self, tool, preview, args=None, result="ok", error=False, speichern=True):
        self.k += 1
        i = {"tool_call_id": f"call_{self.k}"} if self.ids else {}
        if speichern and self.ids:
            self.msgs += [{"role": "assistant", "content": "", "tool_calls": [
                {"id": i["tool_call_id"], "type": "function",
                 "function": {"name": tool, "arguments": json.dumps(args if args is not None else {"x": preview})}}]},
                {"role": "tool", "tool_call_id": i["tool_call_id"], "content": result}]
        self.ev(event="tool.started", tool=tool, preview=preview, **i)
        self.ev(event="tool.completed", tool=tool, duration=0, error=error, preview="" if self.ids else result, **i)
        return self.task

    @property
    def task(self):
        return self.store.get(self.tid)

    @property
    def mark(self):
        return self.task["loop"]["mark"]


class Erkennen(unittest.TestCase):
    def test_gleicher_aufruf_gleiches_ergebnis_erst_markiert_dann_angehalten(self):
        lauf = Lauf()
        for _ in range(2):
            lauf.ruf("read_file", "a.py")
        self.assertIsNone(lauf.mark)
        lauf.ruf("read_file", "a.py")
        m = lauf.mark
        self.assertEqual((m["kind"], m["level"], m["count"], m["limit"], m["confirmed"]), ("repeat", 1, 3, 3, True))
        self.assertEqual(lauf.task["state"], "running", "zuerst nur sichtbar")
        self.assertFalse([c for c in lauf.fake.calls if c[0] == "stop"])
        for _ in range(12):     # nach der Prüfung erst wieder nach RECHECK Aufrufen
            if lauf.ruf("read_file", "a.py")["state"] != "running":
                break
        t = lauf.task
        self.assertEqual((t["state"], t["reason"]), ("paused", "loop_detected"))
        self.assertEqual((lauf.mark["level"], lauf.mark["confirmed"], t["loop"]["pauses"]), (2, True, 1))
        self.assertEqual(len([c for c in lauf.fake.calls if c[0] == "stop"]), 1)
        self.assertIn("dasselbe Ergebnis", nt.loop_info(t)["text"]["de"])
        self.assertTrue(lauf.store.verify_chain(lauf.tid)["ok"])

    def test_fortsetzen_zaehlt_neu_und_behaelt_die_sitzung(self):
        lauf = Lauf()
        while lauf.ruf("read_file", "a.py")["state"] == "running":
            pass
        lauf.ev(event="run.cancelled")
        self.assertEqual(lauf.store.resume(lauf.tid).task["state"], "queued")
        self.assertEqual((lauf.task["loop"]["calls"], lauf.mark, lauf.task["loop"]["pauses"]), ([], None, 1))
        sid = lauf.task["session_id"]
        lauf.ad.start(lauf.tid)
        lauf.seq = 0
        self.assertEqual(lauf.ruf("read_file", "a.py")["state"], "running")
        self.assertIsNone(lauf.mark)
        self.assertEqual([c[1]["session_id"] for c in lauf.fake.calls if c[0] == "start"], [sid, sid])

    def test_gleicher_fehler_auch_bei_wechselnder_ausgabe(self):
        lauf = Lauf()
        for i in range(30):
            if lauf.ruf("terminal", "make", result=f'{{"exit_code": 2, "output": "in {i} ms"}}', error=True)["state"] != "running":
                break
        self.assertEqual((lauf.task["reason"], lauf.mark["kind"]), ("loop_detected", "error"))

    def test_wechselnder_zyklus(self):
        lauf = Lauf()
        for i in range(60):
            if lauf.ruf(*(("patch", "a.py", {"new": "1"}), ("patch", "a.py", {"new": "2"}),
                          ("read_file", "b.py", {}))[i % 3])["state"] != "running":
                break
        self.assertEqual(lauf.task["state"], "paused")

    def test_hinweise_von_hermes_aendern_den_hash_nicht(self):
        """Hermes hängt ab der 2. Wiederholung Hinweise mit laufender Nummer an oder ersetzt das Ergebnis."""
        lauf = Lauf()
        lang = "x" * 600
        texte = [lang, "[hermes note: this result is byte-identical to the read_file result earlier this turn "
                       "(tool_call_id call_1). Refer to that result; it has not changed. Args: {\"a\": [1]}]"]
        for i in range(30):
            r = texte[min(i, 1)] + (f"\n\n[Tool loop warning: idempotent_no_progress_warning; count={i}; read_file "
                                    f"returned the same result {i} times.]" if i else "")
            if lauf.ruf("read_file", "a.py", {"path": "a.py"}, r)["state"] != "running":
                break
        self.assertEqual((lauf.task["state"], lauf.mark["kind"], lauf.mark["confirmed"]), ("paused", "repeat", True))
        a, b = (lo.clean_result("execute_code", json.dumps({"output": "", "duration_seconds": s,
                                                            "kernel": {"execution_count": s}})) for s in (1, 2))
        self.assertEqual(a, b)
        self.assertEqual(lo.clean_result("terminal", "Text\n\n[eigene Ausgabe]"), "Text\n\n[eigene Ausgabe]")


class Legitim(unittest.TestCase):
    """Was weiterlaufen muss, jeweils mit den scharfen Testgrenzen."""

    def test_tests_nach_jeder_aenderung(self):
        for werkzeug in ("patch", "terminal"):
            lauf = Lauf()
            for i in range(30):
                lauf.ruf(werkzeug, "a.py" if werkzeug == "patch" else f"sed -i s/{i}/x/ a.py", {"i": i})
                lauf.ruf("terminal", "pytest -q", {"command": "pytest -q"}, '{"exit_code": 1}', error=True)
            self.assertEqual((lauf.task["state"], lauf.mark), ("running", None), werkzeug)

    def test_gleiche_vorschau_verschiedene_argumente(self):
        """Hermes zeigt bei write_file nur den Pfad, bei terminal nur den ersten Befehl: kein Anhalten, keine Marke."""
        lauf = Lauf()
        for i in range(40):
            lauf.ruf("write_file", "a.py", {"path": "a.py", "content": str(i)})
        self.assertEqual((lauf.task["state"], lauf.mark), ("running", None))
        abfragen = len([c for c in lauf.fake.calls if c[0] == "recent"])
        self.assertTrue(1 <= abfragen <= 40 // lo.RECHECK + 1, abfragen)

    def test_gleicher_aufruf_neues_ergebnis(self):
        lauf = Lauf()
        for i in range(40):
            lauf.ruf("read_file", "log.txt", {"path": "log.txt"}, f"Zeile {i}")
        self.assertEqual((lauf.task["state"], lauf.mark), ("running", None))

    def test_abfragen_zaehlen_nicht(self):
        lauf = Lauf()
        for tool in ("process_manage", "process", "mcp_job_poll", "mcp_x_get_result"):
            for _ in range(30):
                lauf.ruf(tool, "poll s1", {}, "running")
        self.assertEqual((lauf.task["state"], lauf.mark), ("running", None))

    def test_vorgabe_haelt_zwanzig_gleiche_laeufe_aus(self):
        lauf = Lauf(limits={})
        for _ in range(24):
            lauf.ruf("terminal", "pytest -q", {"command": "pytest -q"}, '{"exit_code": 0}')
        self.assertEqual(lauf.task["state"], "running")
        self.assertEqual(lauf.mark["level"], 1, "sichtbar markiert, läuft aber weiter")

    def test_fortschritt_nimmt_die_marke_zurueck(self):
        lauf = Lauf()
        for _ in range(4):
            lauf.ruf("read_file", "a.py")
        self.assertEqual(lauf.mark["level"], 1)
        lauf.ruf("patch", "a.py", {"neu": 1})
        self.assertIsNone(lauf.mark)
        self.assertEqual(lauf.task["state"], "running")


class Unbestaetigt(unittest.TestCase):
    def test_sitzung_nicht_lesbar_nur_markiert(self):
        lauf = Lauf()
        lauf.fake.fail_messages = nt.TransportError("weg")
        for _ in range(60):
            lauf.ruf("read_file", "a.py")
        self.assertEqual((lauf.task["state"], lauf.mark["confirmed"], lauf.mark["level"]), ("running", False, 1))
        self.assertIn("nicht bestätigt", nt.loop_info(lauf.task)["text"]["de"])
        lauf.fake.fail_messages = None      # später lesbar: dann mit Beleg angehalten
        for _ in range(lo.RECHECK + 1):
            if lauf.ruf("read_file", "a.py")["state"] != "running":
                break
        self.assertEqual((lauf.task["reason"], lauf.mark["confirmed"]), ("loop_detected", True))

    def test_ohne_aufruf_id_nie_angehalten(self):
        lauf = Lauf(ids=False)
        for _ in range(40):
            lauf.ruf("read_file", "a.py")
        self.assertEqual((lauf.task["state"], lauf.mark["confirmed"]), ("running", False))
        lauf = Lauf(ids=False)              # weder Vorschau noch ID: nichts vergleichbar
        for _ in range(40):
            lauf.ruf("mcp_x", "")
        self.assertIsNone(lauf.mark)

    def test_doppelte_ids_und_fehlende_nachrichten(self):
        rufe = [["a" * 16, "", 0, lo._h("t", "id", f"c{i}")] for i in range(4)]
        msgs = []
        for i in range(4):
            msgs += [{"role": "assistant", "tool_calls": [{"id": f"c{i}", "function": {"name": "x", "arguments": "{}"}}]},
                     {"role": "tool", "tool_call_id": f"c{i}", "content": "r"}]
        voll = lo.confirmed("t", rufe, msgs)
        self.assertEqual(lo.analyze(voll)["repeat"], 4)
        self.assertEqual(len(lo.confirmed("t", rufe, msgs[:6])), 3, "am Ende noch nicht gespeichert")
        self.assertEqual(lo.analyze(lo.confirmed("t", rufe, msgs[:2] + msgs[4:]))["repeat"], 2, "Lücke = Fortschritt")
        self.assertIsNone(lo.confirmed("t", rufe, msgs + msgs[:1]))
        self.assertIsNone(lo.confirmed("t", rufe, msgs + msgs[1:2]))
        self.assertIsNone(lo.confirmed("t", rufe + rufe[:1], msgs))
        self.assertIsNone(lo.confirmed("t", [["a" * 16, "", 0, ""]], msgs))
        for kaputt in (None, {}, [], [1, {"role": "assistant", "tool_calls": [None, {"id": 1}]}]):
            self.assertIsNone(lo.confirmed("t", rufe, kaputt))

    def test_neuer_zustand_waehrend_der_pruefung(self):
        lauf = Lauf()
        for _ in range(3):
            lauf.ruf("read_file", "a.py")
        n = lauf.task["loop"]["n"]
        hit = {"level": 2, "kind": "repeat", "count": 9, "limit": 5}
        self.assertEqual(lauf.store.record_loop(lauf.tid, n - 1, hit, confirmed=True)[1], None)
        self.assertEqual(lauf.store.record_loop(lauf.tid, n, hit, confirmed=False)[1], None)
        lauf.store.cancel(lauf.tid)
        t, stop = lauf.store.record_loop(lauf.tid, n, hit, confirmed=True)
        self.assertEqual((t["state"], t["reason"], stop), ("paused", "cancel_requested", None))
        lauf.store.record(lauf.tid, [{"type": "run.ended", "data": {"status": "cancelled"}}])
        self.assertEqual(lauf.store.record_loop(lauf.tid, n, hit, confirmed=True)[0]["state"], "cancelled")

    def test_wartet_auf_freigabe_wird_nicht_angehalten(self):
        lauf = Lauf()
        lauf.ruf("read_file", "a.py")
        lauf.ev(event="approval.request", prompt_id="q", execution_generation=1, command="x")
        n = lauf.task["loop"]["n"]
        t, grund = lauf.store.record_loop(lauf.tid, n, {"level": 2, "kind": "repeat", "count": 9, "limit": 5}, confirmed=True)
        self.assertEqual((t["state"], grund, t["loop"]["mark"]["level"]), ("waiting_for_approval", None, 1))


class Speicher(unittest.TestCase):
    def test_neustart_und_grenzen_nur_hashes(self):
        lauf = Lauf(limits={k: 0 for k in lo.DEFAULT_LIMITS})
        geheim = "curl -H geheimes-kennwort-4711"
        for i in range(lo.WINDOW + 30):
            lauf.ruf("terminal", f"{geheim} {i}", result="inhalt-0815")
        lp = lauf.task["loop"]
        self.assertEqual((len(lp["calls"]), lp["n"]), (lo.WINDOW, lo.WINDOW + 30))
        self.assertLess(len(json.dumps(lp)), 8192)
        self.assertNotIn("geheim", json.dumps(lp))
        neu = nt.TaskStore(lauf.root)
        self.assertEqual(neu.get(lauf.tid)["loop"], lp)
        log = [e for e in neu.events(lauf.tid, 2000) if e["type"] == "loop.call"]
        self.assertTrue(log)
        for e in log:
            self.assertEqual(sorted(e["data"]), ["c", "f", "i", "r"])
            self.assertNotIn("geheim", json.dumps(e))
            self.assertNotIn("inhalt", json.dumps(e))

    def test_zaehler_laeuft_nach_neustart_weiter(self):
        lauf = Lauf()
        for _ in range(2):
            lauf.ruf("read_file", "a.py")
        lauf.store = nt.TaskStore(lauf.root)
        lauf.ad = nt.HermesRunsAdapter(lauf.store, lauf.fake, loop_limits=KLEIN)
        lauf.ruf("read_file", "a.py")
        self.assertEqual(lauf.mark["count"], 3)

    def test_ungueltige_ereignisse_sperren_statt_zu_raten(self):
        lauf = Lauf()
        for d in ({"c": "x", "r": "", "f": 0, "i": ""}, {"c": "a" * 16, "r": "", "f": True, "i": ""},
                  {"c": "a" * 16, "r": "Inhalt", "f": 0, "i": ""}, {"c": "a" * 16, "r": "", "f": 8, "i": ""}, {}):
            with self.assertRaises(nt.Corrupt):
                lauf.store.record(lauf.tid, [{"type": "loop.call", "data": d}])
        for typ, d in (("loop.mark", {"kind": None, "next": 1}), ("loop.reset", {})):
            with self.assertRaises(nt.Corrupt):
                lauf.store.record(lauf.tid, [{"type": typ, "data": d}])
        lauf.ruf("read_file", "a")
        with self.assertRaises(nt.Corrupt):
            lauf.store.record(lauf.tid, [{"type": "loop.mark", "data": {"kind": "erfunden", "next": 1}}])

    def test_grenzen_aus_der_konfiguration(self):
        self.assertEqual(lo.normalize_limits(None), lo.DEFAULT_LIMITS)
        g = lo.normalize_limits({"repeat_warn": 10, "repeat_pause": 0, "error_warn": 1, "stale_warn": 30,
                                 "stale_pause": 20, "x": 1})
        self.assertEqual((g["repeat_warn"], g["repeat_pause"]), (10, 0))
        self.assertEqual((g["error_warn"], g["stale_warn"], g["stale_pause"]), (6, 25, 60), "unpassend = Vorgabe")
        for v in (True, -1, "9", 2.5, 1000, 2):
            self.assertEqual(lo.normalize_limits({"repeat_pause": v}), lo.DEFAULT_LIMITS)
        _n[0] += 1
        d = T / f"conf{_n[0]}"
        d.mkdir()
        (d / "tasks.json").write_text('{"loop": {"error_pause": 0}}')
        self.assertEqual(ta.load_config(d)["loop"]["error_pause"], 0)
        self.assertEqual(ta.load_config(d / "fehlt")["loop"], lo.DEFAULT_LIMITS)

    def test_antworten_ohne_hash_liste(self):
        lauf = Lauf()
        for _ in range(3):
            lauf.ruf("read_file", "a.py")
        svc = ta.TasksService(lauf.store, ta.TaskRunner(lauf.store, lauf.fake))
        for info in (svc.detail(lauf.tid)["task"]["loop"], svc.list()["tasks"][0]["loop"],
                     svc.command("admin", lauf.tid, "pause", {})["task"]["loop"]):
            self.assertEqual((info["kind"], sorted(info["text"])), ("repeat", ["de", "en"]))
            self.assertNotIn("calls", info)


class AlteDatei(unittest.TestCase):
    """Aufgabe, wie sie der Code vor M32-06 geschrieben hat: Protokoll und Abbild wörtlich, nicht neu erzeugt. Käme ein
    Feld in task.created oder in einem alten Ereignis dazu, wiche die Faltung vom Abbild ab und sie wäre gesperrt."""
    TID = "t_a1a1a1a1a1a1a1a1"
    EVENTS = [
        [{"type": "task.created", "data": {"id": TID, "title": "Alt", "prompt": "Prüfe", "budget": {}, "kind": "coding",
                                           "session_id": "nuorb-task-a1", "project": None, "create_key": "alt-1",
                                           "created_by": "device:d_0123456789ab"}}],
        [{"type": "transition", "data": {"from": "queued", "to": "running", "reason": "run_start"}},
         {"type": "run.submitting", "data": {"attempt": 1, "route": "voice", "workdir": None, "idempotency_key": "k"}}],
        [{"type": "run.linked", "data": {"run_id": "run_1"}}],
        [{"type": "run.cursor", "data": {"seq": 0}},
         {"type": "action.started", "data": {"id": "c1", "tool": "terminal", "preview": "pytest"}},
         {"type": "usage", "data": {"tool_calls": 1}}],
        [{"type": "run.cursor", "data": {"seq": 1}},
         {"type": "action.finished", "data": {"id": "c1", "tool": "terminal", "error": True, "preview": ""}}],
        [{"type": "run.ended", "data": {"status": "interrupted", "error": "weg"}},
         {"type": "transition", "data": {"from": "running", "to": "interrupted", "reason": "hermes_interrupted"}}],
    ]
    ABBILD = {
        "v": 1, "id": TID, "title": "Alt", "prompt": "Prüfe", "kind": "coding", "session_id": "nuorb-task-a1",
        "project": None, "diff": None, "blocked": None, "run_route": "voice", "archived": False, "archived_at": None,
        "pending_input": None, "forked_from": None, "forks": [], "segments": [], "steers": 0, "state": "interrupted",
        "reason": "hermes_interrupted", "created_at": 1001.0, "updated_at": 1006.0,
        "budget": {"max_tokens": 200000, "max_runtime_s": 3600, "max_steps": 200, "max_tool_calls": 400,
                   "max_retries": 3, "max_cost": 0.0, "approval_timeout_s": 86400, "deadline_at": None},
        "usage": {"tokens_in": 0, "tokens_out": 0, "runtime_s": 4.0, "steps": 0, "tool_calls": 1, "cost": 0,
                  "cost_estimated": False},
        "attempt": 1, "run_id": "run_1", "run_active": False, "clock_since": None, "waiting_since": None,
        "actions": {"run:1": {"tool": "run_submit", "status": "done", "preview": "k"},
                    "c1": {"tool": "terminal", "status": "failed", "preview": "pytest"}},
        "pending_approval": None, "commands": {}, "output_tail": "", "error": "weg", "create_key": "alt-1",
        "created_by": "device:d_0123456789ab", "run_seq": 1, "last_run_status": "interrupted",
    }

    @classmethod
    def schreiben(cls, root):
        d = root / cls.TID
        d.mkdir(mode=0o700)
        prev, zeilen = "", []
        for k, evs in enumerate(cls.EVENTS, 1):
            z = json.dumps({"seq": k, "ts": 1000.0 + k, "prev": prev, "task": cls.TID, "events": evs},
                           ensure_ascii=False, separators=(",", ":")).encode()
            zeilen.append(z)
            prev = hashlib.sha256(z).hexdigest()
        snap = {"v": 1, "seq": len(zeilen), "head": prev, "task": cls.ABBILD}
        for name, data in (("events.jsonl", b"\n".join(zeilen) + b"\n"), ("state.json", json.dumps(snap).encode())):
            (d / name).write_bytes(data)
            os.chmod(d / name, 0o600)

    def test_bleibt_lesbar_startet_ohne_projekt_aber_nicht(self):
        _n[0] += 1
        root = T / f"alt{_n[0]}" / "tasks"
        root.parent.mkdir()
        st = nt.TaskStore(root)
        self.schreiben(root)
        t = st.get(self.TID)
        self.assertEqual(t, self.ABBILD)
        self.assertNotIn("loop", t)
        self.assertTrue(st.verify_chain(self.TID)["ok"])
        self.assertIsNone(st.list()[0]["loop"])
        self.assertEqual(st.recover(), {})
        st.resume(self.TID)
        # T10 (Auftrag 004): „coding“ ohne Projekt läuft nie mehr, auch nicht über das Sprach-Gateway wie früher
        stimme, coding = nt.FakeTransport(), nt.FakeTransport()
        ad = nt.HermesRunsAdapter(st, stimme, transports={"coding": coding})
        with self.assertRaises(nt.TaskError):
            ad.start(self.TID)
        self.assertEqual((stimme.calls, coding.calls, st.get(self.TID)["state"]), ([], [], "queued"))
        self.assertTrue(st.verify_chain(self.TID)["ok"])
        st.cancel(self.TID)
        self.assertEqual(nt.TaskStore(root).get(self.TID)["state"], "cancelled", "abbrechen geht weiter")

    def test_echte_datei_aus_a68dd06_mit_segmenten(self):
        """alte_aufgabe/ stammt unverändert aus dem Code von a68dd06 (git archive), mit zwei rotierten Segmenten."""
        _n[0] += 1
        root = T / f"echt{_n[0]}" / "tasks"
        root.parent.mkdir()
        st = nt.TaskStore(root)
        tid = "t_8ac0249571aaec01"
        ziel = root / tid
        ziel.mkdir(mode=0o700)
        for f in (HIER / "alte_aufgabe" / tid).iterdir():      # git merkt sich 0600 nicht, der Speicher verlangt es
            (ziel / f.name).write_bytes(f.read_bytes())
            os.chmod(ziel / f.name, 0o600)
        vorher = {f.name: f.read_bytes() for f in ziel.iterdir()}
        t = st.get(tid)
        self.assertEqual((t["state"], len(t["segments"]), t["usage"]["tool_calls"]), ("interrupted", 2, 2))
        self.assertTrue({"loop", "usage_reported", "continued_from", "continued_by"}.isdisjoint(t))
        pruefung = st.verify_chain(tid)
        self.assertEqual((pruefung["ok"], pruefung["segments"], pruefung["seq"]), (True, 2, 13))
        svc = ta.TasksService(st, None)
        self.assertEqual(svc.feed("admin", None, 10, True)["tasks"][0]["seq"], 13)
        self.assertEqual(svc.report(tid)["report"]["next"]["how"], "resume")
        self.assertEqual({f.name: f.read_bytes() for f in ziel.iterdir()}, vorher, "Lesen ändert nichts")
        st.resume(tid, acknowledge_unknown=True)
        self.assertTrue(nt.TaskStore(root).verify_chain(tid)["ok"])


if __name__ == "__main__":
    unittest.main()
