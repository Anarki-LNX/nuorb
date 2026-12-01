"""Abbruch von Aufgaben (Befund B2): cancelled steht erst da, wenn der Lauf beendet ist. Der Lauf selbst ist hier ein
Ersatz (FakeTransport). Dass echte Prozesse und Unteragenten enden, prüft nur docker/tools/cancel-e2e.py."""
from __future__ import annotations

import sys
import threading
import unittest
from unittest import mock

from _lade import APP, temp_ordner

sys.path.insert(0, str(APP))
import nuorb_task_feed as nf  # noqa: E402
import nuorb_tasks as nt  # noqa: E402
import tasks_api as ta  # noqa: E402

T = temp_ordner("tasks-abbruch")
_n = [0]
WERKZEUG = {"event": "tool.started", "tool": "terminal", "tool_call_id": "c1", "preview": "make"}
KARTE = {"event": "approval.request", "prompt_id": "r1", "execution_generation": 1, "command": "x"}


class Abbruch(unittest.TestCase):
    def setUp(self):
        _n[0] += 1
        (T / f"r{_n[0]}").mkdir()
        self.store = nt.TaskStore(T / f"r{_n[0]}" / "tasks")
        self.fake = nt.FakeTransport([[WERKZEUG]])
        self.r = ta.TaskRunner(self.store, self.fake, interval=0.05)
        self.r.start(thread=False)
        self.addCleanup(self.r.shutdown)
        self.ad = self.r.adapter

    def laufend(self, *mehr: dict) -> str:
        tid = self.store.create("t", "p").task["id"]
        self.schritt()
        for ev in mehr:
            self.ad.handle_event(tid, ev)
        self.assertTrue(self.store.get(tid)["run_active"])
        return tid

    def schritt(self):
        self.r.step()
        self.r.join_pumps()

    def stopps(self) -> int:
        return [c[0] for c in self.fake.calls].count("stop")

    def stand(self, tid: str) -> tuple:
        t = self.store.get(tid)
        return t["state"], t["run_active"], nt.cancelling(t)

    # ---------------- Status und Sperren, solange der Run läuft
    def test_erst_mit_dem_ende_des_runs_abgebrochen(self):
        tid = self.laufend()
        t = self.ad.cancel(tid, key="a-1").task
        self.assertEqual((t["state"], t["reason"], t["run_active"]), ("paused", nt.CANCEL_REASON, True))
        s = next(x for x in self.store.list() if x["id"] == tid)
        self.assertEqual((s["label"], s["cancelling"]), ("Wird abgebrochen", True))
        self.ad.handle_event(tid, {"event": "run.cancelled"})
        t = self.store.get(tid)
        self.assertEqual((t["state"], t["reason"], t["run_active"]), ("cancelled", "user", False))
        self.assertEqual(t["actions"]["c1"]["status"], "unknown", "die Wirkung des Werkzeugs ist unbekannt")
        # Neu geladen (volle Prüfung des Protokolls) ist es derselbe Stand
        self.assertEqual(nt.TaskStore(self.store.root).get(tid), t)

    def test_nichts_geht_weiter(self):
        tid = self.laufend(KARTE)
        self.ad.cancel(tid)
        self.assertIsNone(self.store.get(tid)["pending_approval"])
        with self.assertRaises(nt.InvalidTransition):
            self.ad.respond_approval(tid, "once", request_id="r1", execution_generation=1)
        with self.assertRaises(nt.InvalidTransition):
            self.store.resume(tid, acknowledge_unknown=True)
        with self.assertRaises(nt.InvalidTransition):
            self.ad.pause(tid)
        with self.assertRaises(nt.TaskError):
            self.ad.steer(tid, "weiter")
        with self.assertRaises(nt.InvalidTransition):
            self.ad.fork(tid, title="f", prompt="p", key="f-1")
        # eine Karte oder Rückfrage, die erst nach dem Abbruch ankommt, öffnet nichts
        self.ad.handle_event(tid, KARTE)
        self.ad.handle_event(tid, {"event": "clarify.request", "prompt_id": "q", "question": "?"})
        t = self.store.get(tid)
        self.assertEqual((t["state"], t["pending_approval"], t["pending_input"]), ("paused", None, None))
        self.assertNotIn("approval", [c[0] for c in self.fake.calls])
        self.assertEqual([c[0] for c in self.fake.calls].count("start"), 1)

    def test_noch_einmal_abbrechen(self):
        tid = self.laufend()
        fehler = []

        def einmal():
            try:
                self.ad.cancel(tid)
            except nt.TaskError as exc:
                fehler.append(exc)
        faeden = [threading.Thread(target=einmal) for _ in range(5)]
        for f in faeden:
            f.start()
        for f in faeden:
            f.join()
        self.assertEqual(fehler, [])
        art = [e["type"] for e in self.store.events(tid)]
        self.assertEqual(art.count("cancel.requested"), 1)
        self.assertEqual(self.ad.cancel(tid, key="k-1").task["state"], "paused")
        self.assertTrue(self.ad.cancel(tid, key="k-1").replayed)
        self.ad.handle_event(tid, {"event": "run.cancelled"})
        self.assertEqual(self.stand(tid), ("cancelled", False, False))
        with self.assertRaises(nt.InvalidTransition):
            self.ad.cancel(tid)

    def test_andere_aufgaben_bleiben(self):
        b = self.store.create("b", "p").task["id"]
        self.store.transition(b, "running", "test")
        tid = self.store.create("a", "p").task["id"]
        self.ad.start(tid)
        vorher = self.store.get(b)
        self.ad.cancel(tid)
        self.ad.handle_event(tid, {"event": "run.cancelled"})
        self.assertEqual(self.store.get(b), vorher)
        self.assertEqual([c for c in self.fake.calls if c[0] == "stop"], [("stop", self.store.get(tid)["run_id"])])

    def test_ohne_aktiven_run_sofort(self):
        tid = self.store.create("t", "p").task["id"]
        self.assertEqual(self.ad.cancel(tid).task["state"], "cancelled")
        tid = self.laufend()
        self.ad.pause(tid)
        self.ad.handle_event(tid, {"event": "run.cancelled"})
        self.assertEqual(self.ad.cancel(tid).task["state"], "cancelled")

    def test_abbruch_beim_pausieren(self):
        tid = self.laufend()
        self.ad.pause(tid)
        self.ad.cancel(tid)
        self.assertEqual(self.stand(tid), ("paused", True, True))
        self.ad.handle_event(tid, {"event": "run.cancelled"})
        self.assertEqual(self.stand(tid), ("cancelled", False, False))

    # ---------------- Ehrliches Ende
    def test_lauf_war_schon_fertig(self):
        tid = self.laufend()
        self.ad.cancel(tid)
        self.ad.handle_event(tid, {"event": "run.completed", "output": "x"})
        t = self.store.get(tid)
        self.assertEqual((t["state"], t["last_run_status"]), ("cancelled", "completed"))
        self.assertTrue(any("schon fertig" in str(e["data"].get("text")) for e in self.store.events(tid)))

    def test_unklares_ende_ist_kein_abbruch(self):
        for antwort in ({"status": "unknown"}, nt.TransportError("HTTP 404", definite=True, status=404)):
            tid = self.laufend()
            self.ad.cancel(tid)
            kw = {"side_effect": antwort} if isinstance(antwort, Exception) else {"return_value": antwort}
            with mock.patch.object(self.fake, "get_run", **kw):
                t = self.ad.check_stopped(tid)
            self.assertEqual((t["state"], t["reason"], t["run_active"]), ("failed", nt.CANCEL_UNKNOWN, False))
            self.assertIn("nicht bestätigt", t["error"])

    # ---------------- Stopp scheitert, Strom reißt ab, Neustart
    def test_gescheiterter_stopp_wird_wiederholt(self):
        tid = self.laufend()
        uhr = [1000.0]
        self.fake.fail_stop = nt.TransportError("weg")
        with mock.patch.object(ta.time, "monotonic", lambda: uhr[0]):
            self.ad.cancel(tid)
            self.schritt()
            n = self.stopps()
            self.schritt()
            self.assertEqual(self.stopps(), n, "nicht in jedem Durchlauf")
            laenge = len(self.store.events(tid, 500))
            for _ in range(5):
                uhr[0] += ta.STOP_RETRY_S + 1
                self.schritt()
            self.assertEqual(self.stopps(), n + 5)
            self.assertEqual(len(self.store.events(tid, 500)), laenge, "Wiederholungen füllen das Protokoll nicht")
            self.assertEqual(self.stand(tid), ("paused", True, True))
            self.fake.fail_stop = None
            uhr[0] += ta.STOP_RETRY_S + 1
            self.schritt()
            self.assertEqual(self.stopps(), n + 6)
            self.fake.runs["run_1"]["status"] = "cancelled"       # das Ereignis selbst ging verloren
            uhr[0] += ta.STOP_RETRY_S + 1
            self.schritt()
        self.assertEqual(self.stand(tid), ("cancelled", False, False))

    def test_hermes_nicht_erreichbar_bleibt_offen(self):
        tid = self.laufend()
        self.ad.cancel(tid)
        with mock.patch.object(self.fake, "get_run", side_effect=nt.TransportError("weg")):
            self.ad.check_stopped(tid)
        self.assertEqual(self.stand(tid), ("paused", True, True))

    def test_neustart_mitten_im_abbruch(self):
        tid = self.laufend()
        self.store.cancel(tid)
        self.r.shutdown()
        store = nt.TaskStore(self.store.root)
        r = ta.TaskRunner(store, self.fake, interval=0.05)
        self.addCleanup(r.shutdown)
        r.start(thread=False)
        t = store.get(tid)
        self.assertEqual((t["state"], t["run_active"]), ("paused", True))
        self.assertGreaterEqual(self.stopps(), 1)
        self.fake.runs["run_1"]["status"] = "interrupted"         # kontrolliert beendetes Gateway
        r.adapter.reconcile(tid)
        self.assertEqual(store.get(tid)["state"], "cancelled")
        self.assertEqual([c[0] for c in self.fake.calls].count("start"), 1, "nichts beginnt von selbst neu")

    def test_abbruch_waehrend_hermes_den_run_annimmt(self):
        """Der Abbruch kommt zwischen Absenden und Antwort an."""
        for art, erwartet in (("ok", ("paused", True, True)), ("abgelehnt", ("cancelled", False, False)),
                              ("unklar", ("failed", False, False)), ("ohne", ("failed", False, False))):
            tid = self.store.create(art, "p").task["id"]
            echt, n = self.fake.start_run, self.stopps()

            def start(body, key, tid=tid, art=art, echt=echt):
                self.store.cancel(tid)
                if art == "ok":
                    return echt(body, key)
                if art == "ohne":
                    return {}
                raise nt.TransportError("x", definite=art == "abgelehnt")
            with mock.patch.object(self.fake, "start_run", start):
                self.ad.start(tid)
            self.assertEqual(self.stand(tid), erwartet, art)
            self.assertEqual(self.stopps() - n, int(art == "ok"), art)

    def test_absturz_vor_der_run_kennung(self):
        tid = self.store.create("t", "p").task["id"]
        self.store.begin_run(tid, route="voice")
        self.store.cancel(tid)
        self.assertEqual(self.stand(tid), ("paused", True, True))
        t = self.ad.reconcile(tid)
        self.assertEqual((t["state"], t["reason"]), ("failed", nt.CANCEL_UNKNOWN))

    def test_volles_protokoll(self):
        tid = self.laufend()
        alt = nt.MAX_LOG, nt.SOFT_LOG
        try:
            nt.MAX_LOG, nt.SOFT_LOG = 16_000, 8_000
            with self.assertRaises(nt.LogFull):
                for _ in range(100):
                    self.store.record(tid, [{"type": "output", "data": {"text": "x" * 1500}}])
            self.assertTrue(nt.cancelling(self.store.cancel(tid).task))
            self.store.record(tid, [{"type": "run.ended", "data": {"status": "cancelled"}}], check_budget=False)
            self.assertEqual(self.store.get(tid)["state"], "cancelled")
        finally:
            nt.MAX_LOG, nt.SOFT_LOG = alt

    # ---------------- Meldungen
    def test_feed_meldet_den_abbruch_nicht_als_pause(self):
        feed = nf.TaskFeed(self.store)
        tid = self.laufend()
        zeiger = feed.read("admin")["cursor"]
        self.store.cancel(tid)
        r = feed.read("admin", zeiger)
        ev = r["events"][-1]
        self.assertEqual((ev["state"], ev["notify"], ev["text"]["en"].split(": ")[-1]), ("paused", False, "Cancelling"))
        self.assertEqual(feed.read("admin")["tasks"][0]["cancelling"], True)
        self.store.record(tid, [{"type": "run.ended", "data": {"status": "cancelled"}}])
        self.assertEqual(feed.read("admin", r["cursor"])["events"][-1]["state"], "cancelled")


if __name__ == "__main__":
    unittest.main()
