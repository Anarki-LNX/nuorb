"""Coding-Weg: Aufgaben mit Sandbox-Projekt laufen über das Coding-Gateway (Arbeitsordner /workspace/<pfad>), allgemeine
über das Sprach-Gateway; ohne eingerichtetes Coding-Gateway bleiben Sandbox-Aufgaben queued mit Grund. Diffs aus den
Ergebnissen von write_file/patch (Hermes v0.23.4), volle Diffs aus der Sitzung, terminal als „unvollständig“.
Kein Netz: zwei FakeTransport (Sprache, Coding)."""
from __future__ import annotations

import json
import os
import sys
import unittest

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
