"""PK5: persistente Aufgaben (nuorb_tasks.py). Zustandsmodell mit allen erlaubten und verbotenen Übergängen,
Absturz mitten im Lauf, Idempotenz, Budget, manipulierte Dateien (fail closed), Symlinks, Adapter mit Fake-Transport.
Kein Netz: nur FakeTransport."""
from __future__ import annotations

import json
import os
import socket
import threading
import time
import unittest
from pathlib import Path

from _lade import APP, lade, temp_ordner

T = temp_ordner("tasks")
tk = lade("nuorb_tasks_test", APP / "nuorb_tasks.py", {})
_n = [0]


class Uhr:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def neu(uhr: Uhr | None = None) -> tuple:
    _n[0] += 1
    uhr = uhr or Uhr()
    root = T / f"r{_n[0]}" / "tasks"
    root.parent.mkdir()
    return tk.TaskStore(root, clock=uhr), uhr, root


def in_zustand(store, ziel: str) -> str:
    """Aufgabe anlegen und auf kürzestem erlaubtem Weg in den Zustand ziel bringen."""
    tid = store.create("t", "p").task["id"]
    wege = {
        "queued": [], "planning": ["planning"], "running": ["running"], "waiting_for_approval": ["running", "waiting_for_approval"],
        "paused": ["paused"], "completed": ["running", "completed"], "failed": ["failed"], "cancelled": ["cancelled"],
        "interrupted": ["running", "interrupted"], "timed_out": ["running", "timed_out"],
    }
    for z in wege[ziel]:
        store.transition(tid, z, "test")
    assert store.get(tid)["state"] == ziel
    return tid


def ereignisse(root: Path, tid: str) -> list[dict]:
    return [json.loads(z) for z in (root / tid / "events.jsonl").read_text().splitlines()]


class Uebergaenge(unittest.TestCase):
    def test_zehn_zustaende_aus_dem_masterauftrag(self):
        self.assertEqual(len(tk.STATES), 10)
        self.assertEqual(set(tk.STATES), {"queued", "planning", "running", "waiting_for_approval", "paused",
                                          "completed", "failed", "cancelled", "interrupted", "timed_out"})
        self.assertEqual(set(tk.LABELS_DE), set(tk.STATES))
        for z in tk.TERMINAL:
            self.assertEqual(tk.TRANSITIONS[z], frozenset())

    def test_alle_erlaubten_uebergaenge(self):
        store, _, _ = neu()
        n = 0
        for von, ziele in tk.TRANSITIONS.items():
            for nach in ziele:
                tid = in_zustand(store, von)
                t = store.transition(tid, nach, "test").task
                self.assertEqual(t["state"], nach, f"{von} → {nach}")
                self.assertEqual(store.get(tid)["state"], nach)
                n += 1
        self.assertGreater(n, 25)

    def test_alle_verbotenen_uebergaenge(self):
        store, uhr, root = neu()
        for von in tk.STATES:
            tid = in_zustand(store, von)
            vorher = (root / tid / "events.jsonl").read_bytes()
            for nach in set(tk.STATES) - tk.TRANSITIONS[von]:
                with self.assertRaises(tk.InvalidTransition, msg=f"{von} → {nach}"):
                    store.transition(tid, nach, "test")
            with self.assertRaises(tk.InvalidTransition):
                store.transition(tid, "archiviert", "test")
            self.assertEqual((root / tid / "events.jsonl").read_bytes(), vorher, "abgelehnt heißt: nichts geschrieben")
            self.assertEqual(store.get(tid)["state"], von)

    def test_kein_selbstuebergang(self):
        for z in tk.STATES:
            self.assertNotIn(z, tk.TRANSITIONS[z])

    def test_endzustaende_auch_nicht_fortsetzbar(self):
        store, _, _ = neu()
        for z in tk.TERMINAL:
            tid = in_zustand(store, z)
            for f in (store.resume, store.pause, store.cancel):
                with self.assertRaises(tk.InvalidTransition):
                    f(tid)

    def test_laufzeit_zaehlt_nur_in_planning_und_running(self):
        store, uhr, _ = neu()
        tid = store.create("t", "p").task["id"]
        uhr.t += 100                                   # queued: zählt nicht
        store.transition(tid, "running", "x")
        uhr.t += 30
        store.transition(tid, "waiting_for_approval", "x")
        uhr.t += 500                                   # Warten auf den Menschen: zählt nicht
        store.transition(tid, "running", "x")
        uhr.t += 20
        t = store.transition(tid, "completed", "x").task
        self.assertEqual(t["usage"]["runtime_s"], 50)


class Persistenz(unittest.TestCase):
    def test_dateien_nur_fuer_nuorb(self):
        store, _, root = neu()
        tid = store.create("t", "p").task["id"]
        self.assertEqual(os.stat(root).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(root / tid).st_mode & 0o777, 0o700)
        for f in ("events.jsonl", "state.json"):
            self.assertEqual(os.stat(root / tid / f).st_mode & 0o777, 0o600, f)
        self.assertFalse([p for p in (root / tid).iterdir() if p.name.endswith(".tmp")])

    def test_neuer_store_liest_alles_wieder(self):
        store, uhr, root = neu()
        tid = store.create("Titel", "Prompt", budget={"max_tokens": 10}).task["id"]
        store.transition(tid, "running", "x")
        store2 = tk.TaskStore(root, clock=uhr)
        t = store2.get(tid)
        self.assertEqual((t["state"], t["title"], t["budget"]["max_tokens"]), ("running", "Titel", 10))
        self.assertEqual([x["id"] for x in store2.list()], [tid])

    def test_protokoll_ist_kette_und_append_only(self):
        store, _, root = neu()
        tid = in_zustand(store, "completed")
        ev = ereignisse(root, tid)
        self.assertEqual([e["seq"] for e in ev], [1, 2, 3])
        self.assertEqual(ev[0]["prev"], "")
        self.assertTrue(all(e["prev"] for e in ev[1:]))

    def test_groessenlimit_pausiert_und_nimmt_nur_sicheres_an(self):
        store, _, root = neu()
        tid = in_zustand(store, "running")
        alt = (tk.MAX_LOG, tk.SOFT_LOG)
        try:
            tk.MAX_LOG, tk.SOFT_LOG = 12_000, 8_000
            with self.assertRaises(tk.LogFull):
                for _ in range(100):
                    store.record(tid, [{"type": "output", "data": {"text": "x" * 1500}}])
            t = store.get(tid)
            self.assertEqual((t["state"], t["reason"]), ("paused", "event_log_full"))
            self.assertLessEqual((root / tid / "events.jsonl").stat().st_size, tk.MAX_LOG)
            with self.assertRaises(tk.LogFull):
                store.resume(tid)
            self.assertEqual(store.cancel(tid).task["state"], "cancelled")   # Abbruch geht noch
        finally:
            tk.MAX_LOG, tk.SOFT_LOG = alt


class Absturz(unittest.TestCase):
    def test_absturz_mitten_im_lauf(self):
        store, uhr, root = neu()
        fake = tk.FakeTransport([[{"event": "run.started"}, {"event": "message.started"},
                                  {"event": "tool.started", "tool": "terminal", "tool_call_id": "c1", "preview": "make"}]])
        ad = tk.HermesRunsAdapter(store, fake)
        tid = store.create("t", "p").task["id"]
        ad.start(tid)
        ad.pump(tid)                                        # Strom endet ohne run.completed: „Absturz“
        self.assertEqual(store.get(tid)["actions"]["c1"]["status"], "started")
        # Prozess weg, neuer Store (Neustart)
        store2 = tk.TaskStore(root, clock=uhr)
        bericht = store2.recover()
        self.assertEqual(bericht, {tid: "interrupted"})
        t = store2.get(tid)
        self.assertEqual((t["state"], t["reason"]), ("interrupted", "process_restart"))
        self.assertNotEqual(t["state"], "completed")
        self.assertEqual(t["actions"]["c1"]["status"], "unknown")
        self.assertTrue(t["run_active"], "ob der Run noch läuft, ist unbekannt")
        # Fortsetzen nur mit ausdrücklicher Entscheidung
        with self.assertRaises(tk.NeedsDecision):
            store2.resume(tid)
        self.assertEqual(store2.get(tid)["state"], "interrupted")
        # zweiter recover ändert nichts mehr
        self.assertEqual(store2.recover(), {})
        t = store2.resume(tid, acknowledge_unknown=True).task
        self.assertEqual(t["state"], "queued")
        self.assertEqual(t["actions"]["c1"]["status"], "unknown_acknowledged")
        self.assertFalse(t["run_active"])
        self.assertEqual([c[0] for c in fake.calls].count("start"), 1, "Neustart startet nichts von selbst")

    def test_absturz_vor_der_run_zuordnung(self):
        """Run-Übermittlung begonnen, Antwort nie verbucht: Übermittlung ist „unbekannt“, nicht wiederholt."""
        store, uhr, root = neu()
        tid = store.create("t", "p").task["id"]
        _, ikey = store.begin_run(tid)
        self.assertEqual(ikey, f"nuorb-{tid}-1")
        store2 = tk.TaskStore(root, clock=uhr)
        store2.recover()
        t = store2.get(tid)
        self.assertEqual(t["state"], "interrupted")
        self.assertEqual(t["actions"]["run:1"]["status"], "unknown")

    def test_abgerissene_letzte_zeile(self):
        store, uhr, root = neu()
        tid = in_zustand(store, "running")
        with open(root / tid / "events.jsonl", "ab") as f:
            f.write(b'{"seq":3,"ts":1,"prev":"ab')          # Absturz während write
        t = tk.TaskStore(root, clock=uhr).get(tid)
        self.assertEqual(t["state"], "running")
        self.assertTrue((root / tid / "events.jsonl").read_bytes().endswith(b"\n"))

    def test_absturz_zwischen_protokoll_und_abbild(self):
        store, uhr, root = neu()
        tid = in_zustand(store, "running")
        alt = (root / tid / "state.json").read_bytes()
        store.transition(tid, "paused", "x")
        (root / tid / "state.json").write_bytes(alt)        # Abbild hinkt hinterher
        os.chmod(root / tid / "state.json", 0o600)
        t = tk.TaskStore(root, clock=uhr).get(tid)
        self.assertEqual(t["state"], "paused")
        self.assertEqual(json.loads((root / tid / "state.json").read_text())["seq"], 3)

    def test_absturz_nach_leerem_ordner(self):
        store, uhr, root = neu()
        (root / "t_00000000000000aa").mkdir(mode=0o700)
        self.assertEqual(store.list(), [])
        self.assertEqual(store.recover(), {})


class Idempotenz(unittest.TestCase):
    def test_anlegen_doppelt(self):
        store, _, root = neu()
        a = store.create("t", "p", key="k-1")
        b = store.create("t", "p", key="k-1")
        self.assertFalse(a.replayed)
        self.assertTrue(b.replayed)
        self.assertEqual(a.task["id"], b.task["id"])
        self.assertEqual(len(store.list()), 1)
        with self.assertRaises(tk.IdempotencyConflict):
            store.create("anders", "p", key="k-1")
        self.assertEqual(oct(os.stat(next((root / "keys").iterdir())).st_mode & 0o777), "0o600")

    def test_anlegen_absturz_nach_index(self):
        store, uhr, root = neu()
        a = store.create("t", "p", key="k-2").task["id"]
        import shutil
        shutil.rmtree(root / a)                             # so, als wäre nur der Index geschrieben
        b = store.create("t", "p", key="k-2")
        self.assertEqual(b.task["id"], a)

    def test_befehl_doppelt(self):
        store, _, root = neu()
        tid = in_zustand(store, "running")
        r1 = store.pause(tid, key="p-1")
        n = len(ereignisse(root, tid))
        r2 = store.pause(tid, key="p-1")
        self.assertTrue(r2.replayed)
        self.assertEqual(len(ereignisse(root, tid)), n, "Wiederholung schreibt nichts")
        with self.assertRaises(tk.IdempotencyConflict):
            store.cancel(tid, key="p-1")
        self.assertEqual(store.get(tid)["state"], "paused")
        self.assertFalse(r1.replayed)

    def test_schluessel_ueberlebt_neustart(self):
        store, uhr, root = neu()
        tid = in_zustand(store, "running")
        store.cancel(tid, key="c-1")
        self.assertTrue(tk.TaskStore(root, clock=uhr).cancel(tid, key="c-1").replayed)

    def test_start_doppelt_startet_einen_run(self):
        store, _, _ = neu()
        fake = tk.FakeTransport([[{"event": "run.completed"}]])
        ad = tk.HermesRunsAdapter(store, fake)
        tid = store.create("t", "p").task["id"]
        ad.start(tid, key="s-1")
        self.assertTrue(ad.start(tid, key="s-1").replayed)
        with self.assertRaises(tk.InvalidTransition):
            ad.start(tid)                                  # ohne Schlüssel: running → kein zweiter Start
        self.assertEqual([c[0] for c in fake.calls].count("start"), 1)
        self.assertEqual(fake.calls[0][2], f"nuorb-{tid}-1")

    def test_ungueltiger_schluessel(self):
        store, _, _ = neu()
        for k in ("", "a b", "ä", "x" * 201):
            with self.assertRaises(tk.TaskError):
                store.create("t", "p", key=k)


class Budget(unittest.TestCase):
    def test_token_ueberschritten_pausiert_und_stoppt(self):
        store, _, _ = neu()
        fake = tk.FakeTransport([[{"event": "message.started"},
                                  {"event": "run.completed", "usage": {"input_tokens": 900, "output_tokens": 200}}]])
        ad = tk.HermesRunsAdapter(store, fake)
        tid = store.create("t", "p", budget={"max_tokens": 1000}).task["id"]
        ad.start(tid)
        t = ad.pump(tid)
        # run.completed bringt die Tokens: erst completed, Budget greift nur in aktiven Zuständen
        self.assertEqual(t["state"], "completed")
        self.assertEqual(t["usage"]["tokens_in"] + t["usage"]["tokens_out"], 1100)

    def test_werkzeugaufrufe_ueberschritten(self):
        store, _, _ = neu()
        evs = [{"event": "tool.started", "tool": "read_file", "tool_call_id": f"c{i}"} for i in range(5)]
        fake = tk.FakeTransport([evs + [{"event": "run.completed"}]])
        ad = tk.HermesRunsAdapter(store, fake)
        tid = store.create("t", "p", budget={"max_tool_calls": 2}).task["id"]
        ad.start(tid)
        t = ad.pump(tid)
        self.assertEqual((t["state"], t["reason"]), ("paused", "budget_tool_calls"))
        self.assertIn(("stop", "run_1"), fake.calls)
        with self.assertRaises(tk.BudgetExceeded):
            store.resume(tid)
        store.set_budget(tid, {"max_tool_calls": 50})
        self.assertEqual(store.get(tid)["budget"]["max_tokens"], tk.DEFAULT_BUDGET["max_tokens"])

    def test_laufzeit_und_tick(self):
        store, uhr, _ = neu()
        tid = store.create("t", "p", budget={"max_runtime_s": 60}).task["id"]
        store.transition(tid, "running", "x")
        uhr.t += 30
        self.assertIsNone(store.tick(tid)[1])
        uhr.t += 31
        t, grund = store.tick(tid)
        self.assertEqual((t["state"], grund), ("paused", "budget_runtime"))
        self.assertAlmostEqual(t["usage"]["runtime_s"], 61)

    def test_schritte(self):
        store, _, _ = neu()
        tid = in_zustand(store, "running")
        store.set_budget(tid, {"max_steps": 1})
        t, grund = store.record(tid, [{"type": "usage", "data": {"steps": 2}}])
        self.assertEqual((t["state"], grund), ("paused", "budget_steps"))

    def test_freigabe_zu_lange_und_frist(self):
        store, uhr, _ = neu()
        tid = store.create("t", "p", budget={"approval_timeout_s": 10}).task["id"]
        store.transition(tid, "running", "x")
        store.transition(tid, "waiting_for_approval", "x")
        uhr.t += 11
        t, grund = store.tick(tid)
        self.assertEqual((t["state"], grund), ("timed_out", "approval_timeout"))
        tid2 = store.create("t", "p", budget={"deadline_at": uhr.t + 5}).task["id"]
        store.transition(tid2, "running", "x")
        uhr.t += 6
        self.assertEqual(store.tick(tid2)[0]["state"], "timed_out")

    def test_kosten_lokal_null_cloud_geschaetzt(self):
        store, _, _ = neu()
        for lokal, preis, erwartet, geschaetzt in ((True, 1.0, 0.0, False), (False, 2.0, 2.0, True)):
            fake = tk.FakeTransport([[{"event": "run.completed", "usage": {"input_tokens": 500, "output_tokens": 500}}]])
            ad = tk.HermesRunsAdapter(store, fake, local_provider=lokal, cost_per_1k_tokens=preis)
            tid = store.create("t", "p").task["id"]
            ad.start(tid)
            u = ad.pump(tid)["usage"]
            self.assertEqual((u["cost"], u["cost_estimated"]), (erwartet, geschaetzt))
        self.assertEqual(tk.DEFAULT_BUDGET["max_cost"], 0.0)

    def test_wiederholungen(self):
        store, _, _ = neu()
        tid = store.create("t", "p", budget={"max_retries": 1}).task["id"]
        for _ in range(2):                                 # Lauf 1 und eine Wiederholung
            store.begin_run(tid)
            store.transition(tid, "interrupted", "x")
            store.resume(tid, acknowledge_unknown=True) if _ == 0 else None
        with self.assertRaises(tk.BudgetExceeded):
            store.resume(tid, acknowledge_unknown=True)

    def test_ungueltiges_budget(self):
        store, _, _ = neu()
        for b in ({"max_tokens": -1}, {"max_tokens": "viel"}, {"max_tokens": True}, {"gibt_es_nicht": 1},
                  {"max_cost": float("nan")}):
            with self.assertRaises(tk.TaskError, msg=b):
                store.create("t", "p", budget=b)


class FailClosed(unittest.TestCase):
    def _gesperrt(self, store, tid):
        with self.assertRaises(tk.TaskLocked):
            store.get(tid)
        for f in (store.pause, store.cancel, store.resume):
            with self.assertRaises(tk.TaskLocked):
                f(tid)
        eintrag = [x for x in store.list() if x["id"] == tid][0]
        self.assertTrue(eintrag["locked"])
        self.assertIn(tid, store.locked())

    def test_zustand_manipuliert(self):
        store, uhr, root = neu()
        tid = in_zustand(store, "waiting_for_approval")
        s = json.loads((root / tid / "state.json").read_text())
        s["task"]["state"] = "completed"
        (root / tid / "state.json").write_text(json.dumps(s))
        os.chmod(root / tid / "state.json", 0o600)
        store2 = tk.TaskStore(root, clock=uhr)
        self._gesperrt(store2, tid)
        fake = tk.FakeTransport()
        with self.assertRaises(tk.TaskLocked):
            tk.HermesRunsAdapter(store2, fake).start(tid)
        self.assertEqual(fake.calls, [], "gesperrt heißt: nicht ausgeführt")
        self.assertEqual(json.loads((root / tid / "state.json").read_text())["task"]["state"], "completed",
                         "nichts überschrieben")
        self.assertEqual(store2.recover(), {tid: "locked"})

    def test_zustand_kein_json(self):
        store, uhr, root = neu()
        tid = in_zustand(store, "running")
        (root / tid / "state.json").write_text("{kaputt")
        self._gesperrt(tk.TaskStore(root, clock=uhr), tid)

    def test_zustand_fehlt(self):
        store, uhr, root = neu()
        tid = in_zustand(store, "running")
        (root / tid / "state.json").unlink()
        self._gesperrt(tk.TaskStore(root, clock=uhr), tid)

    def test_protokoll_mittendrin_geaendert(self):
        store, uhr, root = neu()
        tid = in_zustand(store, "completed")
        zeilen = (root / tid / "events.jsonl").read_text().splitlines()
        zeilen[1] = zeilen[1].replace('"running"', '"completed"')
        (root / tid / "events.jsonl").write_text("\n".join(zeilen) + "\n")
        self._gesperrt(tk.TaskStore(root, clock=uhr), tid)

    def test_protokoll_gekuerzt(self):
        store, uhr, root = neu()
        tid = in_zustand(store, "completed")
        zeilen = (root / tid / "events.jsonl").read_text().splitlines()
        (root / tid / "events.jsonl").write_text("\n".join(zeilen[:2]) + "\n")
        self._gesperrt(tk.TaskStore(root, clock=uhr), tid)

    def test_protokoll_mit_verbotenem_uebergang(self):
        """Kette und Abbild stimmig nachgerechnet, aber completed → running: Faltung lehnt ab."""
        store, uhr, root = neu()
        tid = in_zustand(store, "completed")
        ev = ereignisse(root, tid)
        rec = {"seq": 4, "ts": 1, "prev": tk._sha(tk._line_bytes(ev[-1])), "task": tid,
               "events": [{"type": "transition", "data": {"from": "completed", "to": "running", "reason": "x"}}]}
        with open(root / tid / "events.jsonl", "ab") as f:
            f.write(tk._line_bytes(rec) + b"\n")
        self._gesperrt(tk.TaskStore(root, clock=uhr), tid)

    def test_unbekannter_ereignistyp(self):
        store, uhr, root = neu()
        tid = in_zustand(store, "running")
        ev = ereignisse(root, tid)
        rec = {"seq": 3, "ts": 1, "prev": tk._sha(tk._line_bytes(ev[-1])), "task": tid,
               "events": [{"type": "shell.exec", "data": {"cmd": "rm -rf /"}}]}
        with open(root / tid / "events.jsonl", "ab") as f:
            f.write(tk._line_bytes(rec) + b"\n")
        self._gesperrt(tk.TaskStore(root, clock=uhr), tid)

    def test_fremde_aufgabe_im_protokoll(self):
        store, uhr, root = neu()
        a = in_zustand(store, "running")
        b = in_zustand(store, "queued")
        (root / b / "events.jsonl").write_bytes((root / a / "events.jsonl").read_bytes())
        self._gesperrt(tk.TaskStore(root, clock=uhr), b)

    def test_zu_offene_rechte(self):
        store, uhr, root = neu()
        tid = in_zustand(store, "running")
        os.chmod(root / tid / "events.jsonl", 0o644)
        self._gesperrt(tk.TaskStore(root, clock=uhr), tid)
        os.chmod(root / tid / "events.jsonl", 0o600)
        os.chmod(root / tid, 0o755)
        self._gesperrt(tk.TaskStore(root, clock=uhr), tid)

    def test_harter_link(self):
        store, uhr, root = neu()
        tid = in_zustand(store, "running")
        os.link(root / tid / "events.jsonl", T / f"link-{tid}")
        self._gesperrt(tk.TaskStore(root, clock=uhr), tid)

    def test_andere_aufgaben_bleiben_nutzbar(self):
        store, uhr, root = neu()
        gut = in_zustand(store, "running")
        boese = in_zustand(store, "running")
        (root / boese / "state.json").write_text("{}")
        store2 = tk.TaskStore(root, clock=uhr)
        self.assertEqual(store2.recover(), {gut: "interrupted", boese: "locked"})
        self.assertEqual(store2.get(gut)["state"], "interrupted")


class Symlinks(unittest.TestCase):
    def test_symlink_als_aufgabenordner(self):
        store, uhr, root = neu()
        echt = in_zustand(store, "running")
        ziel = T / f"fremd-{_n[0]}"
        ziel.mkdir(mode=0o700)
        os.symlink(root / echt, root / "t_00000000000000ff")
        self.assertIn("t_00000000000000ff", store.locked() | {x["id"]: 1 for x in store.list() if x["locked"]})
        with self.assertRaises(tk.TaskLocked):
            store.cancel("t_00000000000000ff")

    def test_symlink_als_protokoll(self):
        store, uhr, root = neu()
        tid = in_zustand(store, "running")
        fremd = T / f"fremd-log-{_n[0]}"
        fremd.write_bytes((root / tid / "events.jsonl").read_bytes())
        os.chmod(fremd, 0o600)
        (root / tid / "events.jsonl").unlink()
        os.symlink(fremd, root / tid / "events.jsonl")
        store2 = tk.TaskStore(root, clock=uhr)
        with self.assertRaises(tk.TaskLocked):
            store2.get(tid)
        with self.assertRaises(tk.TaskLocked):
            store2.record(tid, [{"type": "note", "data": {"text": "x"}}])
        self.assertEqual(len(fremd.read_text().splitlines()), 2, "über den Symlink wurde nicht geschrieben")

    def test_symlink_als_abbild(self):
        store, uhr, root = neu()
        tid = in_zustand(store, "running")
        fremd = T / f"fremd-state-{_n[0]}"
        fremd.write_bytes((root / tid / "state.json").read_bytes())
        (root / tid / "state.json").unlink()
        os.symlink(fremd, root / tid / "state.json")
        with self.assertRaises(tk.TaskLocked):
            tk.TaskStore(root, clock=uhr).get(tid)

    def test_symlink_als_zustandsordner(self):
        _n[0] += 1
        basis = T / f"r{_n[0]}"
        basis.mkdir()
        (basis / "echt").mkdir(mode=0o700)
        os.symlink(basis / "echt", basis / "tasks")
        with self.assertRaises(OSError):
            tk.TaskStore(basis / "tasks")
        os.symlink(basis / "echt", basis / "zwischen")
        with self.assertRaises(OSError):
            tk.TaskStore(basis / "zwischen" / "tasks")

    def test_symlink_als_schluesselindex(self):
        store, uhr, root = neu()
        fremd = T / f"fremd-keys-{_n[0]}"
        fremd.mkdir(mode=0o700)
        os.rmdir(root / "keys")
        os.symlink(fremd, root / "keys")
        with self.assertRaises(OSError):
            tk.TaskStore(root, clock=uhr)
        with self.assertRaises(OSError):
            store.create("t", "p", key="k")
        self.assertEqual(list(fremd.iterdir()), [])

    def test_fremde_eintraege_werden_uebergangen(self):
        store, _, root = neu()
        tid = in_zustand(store, "queued")
        (root / "notiz.txt").write_text("x")
        (root / "t_kurz").mkdir()
        self.assertEqual([x["id"] for x in store.list()], [tid])
        with self.assertRaises(tk.TaskNotFound):
            store.get("../etwas")


class Adapter(unittest.TestCase):
    def test_lauf_mit_freigabe(self):
        store, _, _ = neu()
        fake = tk.FakeTransport([[
            {"event": "run.started"}, {"event": "message.started"}, {"event": "message.delta", "delta": "Hallo "},
            {"event": "tool.started", "tool": "terminal", "tool_call_id": "c1", "preview": "rm -r old"},
            {"event": "approval.request", "prompt_id": "p9", "execution_generation": 3, "command": "rm -r old"},
        ], [
            {"event": "approval.responded", "choice": "once"},
            {"event": "tool.completed", "tool": "terminal", "tool_call_id": "c1", "error": False},
            {"event": "message.delta", "delta": "fertig"},
            {"event": "run.completed", "usage": {"input_tokens": 10, "output_tokens": 5, "api_calls": 2}},
        ]])
        ad = tk.HermesRunsAdapter(store, fake)
        tid = store.create("t", "p").task["id"]
        t = ad.start(tid).task
        self.assertEqual((t["state"], t["run_id"]), ("running", "run_1"))
        self.assertEqual(fake.calls[0][1], {"input": "p", "session_id": t["session_id"]})
        t = ad.pump(tid)
        self.assertEqual(t["state"], "waiting_for_approval")
        self.assertEqual(t["pending_approval"]["request_id"], "p9")
        with self.assertRaises(tk.TaskError):
            ad.respond_approval(tid, "always")              # nur once/deny
        ad.respond_approval(tid, "once", key="a-1", request_id="p9", execution_generation=3)
        self.assertTrue(ad.respond_approval(tid, "once", key="a-1", request_id="p9").replayed)
        self.assertEqual([c for c in fake.calls if c[0] == "approval"],
                         [("approval", "run_1", {"choice": "once", "request_id": "p9", "execution_generation": 3})])
        # Fortsetzung des Stroms (zweites Skript an denselben Run hängen)
        fake.runs["run_1"]["events"] += fake.scripts.pop(0)   # Strom geht weiter, Neuverbinden ab letzter seq
        t = ad.pump(tid)
        self.assertEqual(t["state"], "completed")
        self.assertEqual(t["actions"]["c1"]["status"], "done")
        self.assertEqual(t["output_tail"], "Hallo fertig")
        self.assertEqual((t["usage"]["steps"], t["usage"]["tool_calls"], t["usage"]["tokens_in"]), (1, 1, 10))
        self.assertFalse(t["run_active"])

    def test_fertig_mit_offener_aktion_ist_nicht_abgeschlossen(self):
        store, _, _ = neu()
        fake = tk.FakeTransport([[{"event": "tool.started", "tool": "terminal", "tool_call_id": "c1"},
                                  {"event": "run.completed"}]])
        ad = tk.HermesRunsAdapter(store, fake)
        tid = store.create("t", "p").task["id"]
        ad.start(tid)
        t = ad.pump(tid)
        self.assertEqual(t["state"], "interrupted")
        self.assertEqual(t["actions"]["c1"]["status"], "unknown")

    def test_pause_stoppt_run_und_fortsetzen_neuer_run_selbe_session(self):
        store, _, _ = neu()
        fake = tk.FakeTransport([[{"event": "run.cancelled"}], [{"event": "run.completed"}]])
        ad = tk.HermesRunsAdapter(store, fake)
        tid = store.create("t", "p").task["id"]
        sid = ad.start(tid).task["session_id"]
        ad.pause(tid, key="pz")
        self.assertIn(("stop", "run_1"), fake.calls)
        t = ad.pump(tid)                                    # Hermes meldet cancelled: Aufgabe bleibt pausiert
        self.assertEqual((t["state"], t["last_run_status"], t["run_active"]), ("paused", "cancelled", False))
        store.resume(tid)
        t = ad.start(tid).task
        self.assertEqual((t["attempt"], t["run_id"]), (2, "run_2"))
        starts = [c for c in fake.calls if c[0] == "start"]
        self.assertEqual(starts[1][1]["session_id"], sid)
        self.assertEqual(starts[1][2], f"nuorb-{tid}-2")
        self.assertEqual(ad.pump(tid)["state"], "completed")

    def test_abbruch(self):
        store, _, _ = neu()
        fake = tk.FakeTransport([[{"event": "run.cancelled"}]])
        ad = tk.HermesRunsAdapter(store, fake)
        tid = store.create("t", "p").task["id"]
        ad.start(tid)
        self.assertEqual((t := ad.cancel(tid).task)["state"], "paused", "solange der Run läuft, ist nichts abgebrochen")
        self.assertTrue(tk.cancelling(t))
        self.assertEqual(ad.pump(tid)["state"], "cancelled")
        self.assertIn(("stop", "run_1"), fake.calls)

    def test_stop_fehlgeschlagen_wird_notiert(self):
        store, _, root = neu()
        fake = tk.FakeTransport([[]])
        fake.fail_stop = tk.TransportError("weg")
        ad = tk.HermesRunsAdapter(store, fake)
        tid = store.create("t", "p").task["id"]
        ad.start(tid)
        t = ad.cancel(tid).task
        self.assertEqual((t["state"], t["run_active"], tk.cancelling(t)), ("paused", True, True))
        self.assertIn("stop fehlgeschlagen", json.dumps(ereignisse(root, tid)))

    def test_start_abgelehnt_und_unklar(self):
        store, _, _ = neu()
        fake = tk.FakeTransport()
        ad = tk.HermesRunsAdapter(store, fake)
        fake.fail_start = tk.TransportError("HTTP 400", definite=True, status=400)
        tid = store.create("t", "p").task["id"]
        self.assertEqual(ad.start(tid).task["state"], "failed")
        fake.fail_start = tk.TransportError("Zeitüberschreitung")
        tid = store.create("t", "p").task["id"]
        t = ad.start(tid).task
        self.assertEqual((t["state"], t["reason"]), ("interrupted", "submit_unknown"))
        self.assertEqual(t["actions"]["run:1"]["status"], "unknown")

    def test_reconcile_nach_neustart(self):
        store, uhr, root = neu()
        fake = tk.FakeTransport([[{"event": "tool.started", "tool": "x", "tool_call_id": "c1"}]])
        ad = tk.HermesRunsAdapter(store, fake)
        tid = store.create("t", "p").task["id"]
        ad.start(tid)
        ad.pump(tid)
        store2 = tk.TaskStore(root, clock=uhr)
        store2.recover()
        ad2 = tk.HermesRunsAdapter(store2, fake)
        t = ad2.reconcile(tid)                              # Hermes meldet running: verwaister Run wird gestoppt
        self.assertIn(("stop", "run_1"), fake.calls)
        self.assertTrue(t["run_active"])
        fake.runs["run_1"]["status"] = "cancelled"
        t = ad2.reconcile(tid)
        self.assertFalse(t["run_active"])
        self.assertEqual(t["state"], "interrupted", "nie stillschweigend abgeschlossen")
        with self.assertRaises(tk.NeedsDecision):           # c1 bleibt unbekannt
            store2.resume(tid)

    def test_fremdes_und_unbekanntes_ereignis(self):
        store, _, root = neu()
        fake = tk.FakeTransport([[{"event": "tool.exec_raw", "cmd": "x"}, {"event": "run.completed"}]])
        ad = tk.HermesRunsAdapter(store, fake)
        tid = store.create("t", "p").task["id"]
        ad.start(tid)
        self.assertEqual(ad.pump(tid)["state"], "completed")
        self.assertIn("unbekanntes Ereignis tool.exec_raw", json.dumps(ereignisse(root, tid), ensure_ascii=False))
        ad.handle_event  # noqa: B018
        self.assertEqual(ad.map_event(store.get(tid), {"event": "run.completed"})[-1]["type"], "run.ended")

    def test_iterationsgrenze_von_hermes_pausiert(self):
        store, _, _ = neu()
        fake = tk.FakeTransport([[{"event": "run.failed", "turn_exit_reason": "iteration_budget"}]])
        ad = tk.HermesRunsAdapter(store, fake)
        tid = store.create("t", "p").task["id"]
        ad.start(tid)
        t = ad.pump(tid)
        self.assertEqual((t["state"], t["reason"]), ("paused", "budget_steps"))

    def test_sse_parser(self):
        roh = [b": open\n", b"\n", b"id: 1\n", b'data: {"event":"run.started","run_id":"r"}\n', b"\n",
               b": keepalive\n", b"\n", b"data: kein json\n", b"\n", b'data: {"event":"run.completed"}\n']
        self.assertEqual([e["event"] for e in tk.parse_sse(roh)], ["run.started", "run.completed"])

    def test_http_transport_nur_lokal(self):
        for u in ("http://example.org:8642", "https://127.0.0.1:8642", "http://127.0.0.1:8642/x", "http://192.168.1.50:1"):
            with self.assertRaises(ValueError):
                tk.HttpTransport(u)
        tk.HttpTransport("http://127.0.0.1:8642")           # nur Aufbau, kein Netzaufruf

    def test_http_transport_prueft_lauscher_vor_dem_schluessel(self):
        # Review Gate D G2 (review6-exp/exp_portsquat.py): ein fremder Lauscher bekommt den Schlüssel nicht
        import http.server
        import threading
        seen: list = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"run_id": "run_x", "status": "started"}')

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            port = srv.server_address[1]
            base, key = f"http://127.0.0.1:{port}", "GEHEIMER-CODING-SCHLUESSEL-0123456789"
            gefragt: list = []

            def fremd(p):
                gefragt.append(p)
                return "coding gateway (127.0.0.1:%d) is held by uid 10000, expected 10020" % p
            t = tk.HttpTransport(base, key=key, listener_check=fremd)
            with self.assertRaises(tk.TransportError) as cm:
                t.start_run({"input": "x"}, "idem-1")
            self.assertIn("Schlüssel nicht gesendet", str(cm.exception))
            self.assertFalse(cm.exception.definite)
            self.assertEqual((gefragt, seen), ([port], []))

            def kaputt(p):
                raise RuntimeError("x")
            with self.assertRaises(tk.TransportError):
                tk.HttpTransport(base, key=key, listener_check=kaputt).get_run("r")
            self.assertEqual(seen, [], "Prüfung gescheitert: fail closed")

            # echte Prüfung über /proc/net/tcp: Lauscher gehört uns, erwartet wird eine andere uid
            jc = lade("nuorb_common_tasks_g2", APP / "nuorb_common.py", {})
            if os.path.exists("/proc/net/tcp"):
                andere = tk.HttpTransport(base, key=key,
                                          listener_check=lambda p: jc.listener_problem(p, os.getuid() + 1, "test"))
                with self.assertRaises(tk.TransportError):
                    andere.start_run({"input": "x"}, "idem-2")
                self.assertEqual(seen, [])
                eigen = tk.HttpTransport(base, key=key, listener_check=lambda p: jc.listener_problem(p, os.getuid()))
                self.assertEqual(eigen.start_run({"input": "x"}, "idem-3")["run_id"], "run_x")
                self.assertEqual(seen, [f"Bearer {key}"])
        finally:
            srv.shutdown()
            srv.server_close()

    def _server(self, seen: list, umleiten: tuple[int, str] | None = None):
        import http.server
        import threading

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append((self.server.server_address[1], self.path, self.headers.get("Authorization")))
                self.send_response(umleiten[0] if umleiten else 200)
                if umleiten:
                    self.send_header("Location", umleiten[1])
                self.end_headers()
                self.wfile.write(b'{"run_id": "run_x"}')
            do_POST = do_GET

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv

    def test_http_transport_nie_ueber_einen_proxy(self):
        # Review Welle 3 W4 (review7-exp/exp_listener.py Versuch 2): der Bearer geht nie an einen Proxy-Server
        import urllib.request
        from unittest import mock
        seen: list = []
        ziel, proxy = self._server(seen), self._server(seen)
        pu, port = f"http://127.0.0.1:{proxy.server_address[1]}", ziel.server_address[1]
        env = {k: pu for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")}
        env.update(no_proxy="", NO_PROXY="")
        with mock.patch.dict(os.environ, env), mock.patch.object(urllib.request, "_opener", None):
            r = tk.HttpTransport(f"http://127.0.0.1:{port}", key="GEHEIM").get_run("r1")
        self.assertEqual(r["run_id"], "run_x")
        self.assertEqual(seen, [(port, "/v1/runs/r1", "Bearer GEHEIM")])

    def test_http_transport_folgt_keiner_weiterleitung(self):
        # W4/W9 (Versuch 3): der gültige Lauscher leitet um, der zweite Port bekommt weder Anfrage noch Schlüssel
        seen: list = []
        ziel = self._server(seen)
        for code in (301, 302, 303, 307, 308):
            um = self._server(seen, (code, f"http://127.0.0.1:{ziel.server_address[1]}/ziel"))
            seen.clear()
            t = tk.HttpTransport(f"http://127.0.0.1:{um.server_address[1]}", key="GEHEIM")
            for aufruf in (lambda t=t: t.get_run("r"), lambda t=t: t.start_run({"input": "x"}, "i"),
                           lambda t=t: list(t.events("r"))):
                with self.assertRaises(tk.TransportError) as cm:
                    aufruf()
                self.assertEqual((cm.exception.status, cm.exception.definite), (code, False))
            self.assertEqual([s[0] for s in seen], [um.server_address[1]] * 3, code)

    def test_http_transport_prueft_die_gegenstelle_der_verbindung(self):
        # W9 (Versuch 4): nach dem Aufbau, vor dem Schlüssel, auf genau dem Socket, auf dem danach gesendet wird
        seen: list = []
        port = self._server(seen).server_address[1]
        base, geprueft = f"http://127.0.0.1:{port}", []

        def fremd(sock):
            geprueft.append((sock.getpeername(), list(seen)))
            return "peer is uid 10000, expected 10020"

        def kaputt(sock):
            raise RuntimeError("x")
        for check in (fremd, kaputt):
            with self.assertRaises(tk.TransportError) as cm:
                tk.HttpTransport(base, key="GEHEIM", peer_check=check).start_run({"input": "x"}, "i")
            self.assertIn("Schlüssel nicht gesendet", str(cm.exception))
            self.assertFalse(cm.exception.definite)
        self.assertEqual((geprueft, seen), ([(("127.0.0.1", port), [])], []))

        def getrennt(sock):   # Verbindung nach der Prüfung weg: nie eine neue, ungeprüfte aufbauen
            sock.close()
        with self.assertRaises(tk.TransportError):
            tk.HttpTransport(base, key="GEHEIM", peer_check=getrennt).get_run("r")
        self.assertEqual(seen, [])
        if not os.path.exists("/proc/net/tcp"):
            self.skipTest("kein /proc/net/tcp")
        jc = lade("nuorb_common_tasks_w9", APP / "nuorb_common.py", {})
        with self.assertRaises(tk.TransportError) as cm:
            tk.HttpTransport(base, key="GEHEIM",
                             peer_check=lambda s: jc.peer_problem(s, os.getuid() + 1,
                                                                  wait=10.0 if os.getuid() else 0.5)).get_run("r")
        # Als root (Unit-Lauf im Image) gilt uid 0 als Übergang: abgelehnt wird erst nach der Wartezeit
        self.assertIn(f"uid {os.getuid()}" if os.getuid() else "not accepted in time", str(cm.exception))
        self.assertIn("Schlüssel nicht gesendet", str(cm.exception))
        self.assertEqual(seen, [])
        t = tk.HttpTransport(base, key="GEHEIM", peer_check=lambda s: jc.peer_problem(s, os.getuid()))
        self.assertEqual(t.get_run("r")["run_id"], "run_x")
        self.assertEqual(len(seen), 1)

    def test_http_transport_fehler_im_body(self):
        """Review 3b X8 (exp8_b.py): Fehler nach dem Antwortkopf sind TransportError mit definite=False."""
        kopf = b"HTTP/1.1 200 OK\r\n"
        chunked = kopf + b"Transfer-Encoding: chunked\r\n\r\nb\r\ndata: {\"a\":\r\n"
        faelle = {"kein json": (kopf + b"Content-Length: 2\r\n\r\nxx", 0),
                  "kein objekt": (kopf + b"Content-Length: 2\r\n\r\n[]", 0),
                  "abgeschnitten": (kopf + b"Content-Length: 50\r\n\r\n{", 0),
                  "haengt": (kopf + b"Content-Length: 50\r\n\r\n{", 2),
                  "zu tief": (kopf + b"Content-Length: 100000\r\n\r\n" + b"[" * 100_000, 0),
                  "strom": (chunked + b"f\r\nx", 0)}
        for name, (antwort, offen) in faelle.items():
            with self.subTest(name=name), socket.create_server(("127.0.0.1", 0)) as s:
                def bedienen(s=s, antwort=antwort, offen=offen):
                    c, _ = s.accept()
                    with c:
                        c.recv(65536)
                        c.sendall(antwort)
                        time.sleep(offen)
                th = threading.Thread(target=bedienen, daemon=True)
                th.start()
                t = tk.HttpTransport(f"http://127.0.0.1:{s.getsockname()[1]}", key="GEHEIM", timeout=0.5)
                with self.assertRaises(tk.TransportError) as cm:
                    list(t.events("r")) if name == "strom" else t.get_run("r")
                self.assertFalse(cm.exception.definite)
                self.assertIsNone(cm.exception.status)
                th.join(5)

    def test_http_transport_schluessel_nie_in_der_meldung(self):
        """Review 3b X8: gilt für jeden Weg über HttpTransport, also auch für 8642."""
        seen: list = []
        base = f"http://127.0.0.1:{self._server(seen).server_address[1]}"
        for key in ("GEHEIM\nX: y", "GEHEIM\r\n", "GEHEIM mit Leerzeichen", "GEHEIMÄ", "GEHEIM\0"):
            for k in (key, lambda key=key: key):
                with self.subTest(key=key), self.assertRaises(tk.TransportError) as cm:
                    tk.HttpTransport(base, key=k).get_run("r")
                self.assertNotIn("GEHEIM", str(cm.exception))
                self.assertIsNone(cm.exception.__cause__)
        with self.assertRaises(tk.TransportError) as cm:
            tk.HttpTransport(base, key="GEHEIM").start_run({"input": "x"}, "i\nKOPFZEILE")
        self.assertNotIn("KOPFZEILE", str(cm.exception))
        self.assertEqual(seen, [])

    def test_http_transport_tausch_zwischen_pruefung_und_verbindung(self):
        # exp_listener.py Versuch 4: der Port wechselt nach der Vorprüfung den Lauscher. Die Vorprüfung meldet frei,
        # die Gegenstelle der Verbindung entscheidet.
        seen: list = []
        port = self._server(seen).server_address[1]
        t = tk.HttpTransport(f"http://127.0.0.1:{port}", key="GEHEIM", listener_check=lambda p: None,
                             peer_check=lambda s: "peer is uid 10000, expected 10020")
        with self.assertRaises(tk.TransportError):
            t.get_run("r")
        self.assertEqual(seen, [])

    def test_http_transport_fehlerstatus_und_kaputte_antwort(self):
        seen: list = []
        for code, sicher in ((409, True), (503, False)):
            t = tk.HttpTransport(f"http://127.0.0.1:{self._server(seen, (code, 'x')).server_address[1]}", key="k")
            with self.assertRaises(tk.TransportError) as cm:
                t.get_run("r")
            self.assertEqual((cm.exception.status, cm.exception.definite), (code, sicher))
        import socket
        import threading
        with socket.socket() as s:   # Server hält die Verbindung trotz „Connection: close“ offen: Antwort bleibt lesbar
            s.bind(("127.0.0.1", 0))
            s.listen(2)
            offen: list = []

            def keepalive():
                for body in (b'{"run_id": "run_k"}', b'data: {"event": "run.completed"}\n\n'):
                    c = s.accept()[0]
                    offen.append(c)
                    c.recv(4096)
                    c.sendall(b"HTTP/1.1 200 OK\r\nConnection: keep-alive\r\nContent-Length: %d\r\n\r\n" % len(body))
                    c.sendall(body)
            th = threading.Thread(target=keepalive)
            th.start()
            t = tk.HttpTransport(f"http://localhost:{s.getsockname()[1]}", key="k", timeout=5)
            self.assertEqual(t.get_run("r"), {"run_id": "run_k"})
            self.assertEqual(list(t.events("r")), [{"event": "run.completed"}])
            th.join()
            for c in offen:
                c.close()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)

            def muell():
                c = s.accept()[0]
                with c:
                    c.recv(4096)
                    c.sendall(b"kein http\r\n\r\n")
            th = threading.Thread(target=muell)
            th.start()
            with self.assertRaises(tk.TransportError):
                tk.HttpTransport(f"http://127.0.0.1:{s.getsockname()[1]}", key="k").get_run("r")
            th.join()


if __name__ == "__main__":
    unittest.main()
