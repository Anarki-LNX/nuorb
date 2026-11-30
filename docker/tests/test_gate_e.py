"""Gate E (Multi-Agent im Coding-Profil): Unteragenten (Hermes delegate_task) erben die Sicherheitsgrenzen.

Policy-Dienst (docker/app/nuorb_policyd.py): delegate_task im Modus „coding“ nur mit Budget aus rules.json, Budget je
Unterhaltung (Kinder tragen die conversation_id der Eltern), Marke gilt für Eltern und Kinder, Regeln (deny/confirm)
gelten weiter, ohne Kennung kein Delegieren. Dazu der Harness docker/tools/coding-poc.py (Auswertung der Läufe).
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from _lade import APP, lade, temp_ordner

T = temp_ordner("gatee")
ENV = {"HERMES_HOME": str(T), "NUORB_POLICY_RULES": str(T / "pol/rules.json"), "NUORB_POLICY_STATE": str(T / "pol/state")}
pd = lade("nuorb_policyd_gatee", APP / "nuorb_policyd.py", ENV)
co = lade("nuorb_coding_gatee", APP / "nuorb_coding.py", {})
poc = lade("coding_poc_gatee", APP.parent / "tools" / "coding-poc.py", {})

BUDGET = '{"rules": [{"match": "delegate_task", "level": "allow", "budget": 3}]}'


class DelegationImCoding(unittest.TestCase):
    CODE = os.getuid() + 7

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ge-", dir=T))
        self.store = pd.Store(self.dir / "state")
        self.store.prepare()
        self.rules = self.dir / "rules.json"
        self.mode = self.dir / "mode.json"
        self.alt = pd.coding_uids
        pd.coding_uids = lambda: frozenset({self.CODE})

    def tearDown(self):
        pd.coding_uids = self.alt

    def frage(self, tool, args=None, *, session="eltern-1", conv="eltern-1", uid=None, op="pre"):
        extra = {"conversation_id": conv} if conv is not None else {}
        req = {"op": op, "payload": {"tool_name": tool, "tool_input": args or {}, "session_id": session, "extra": extra}}
        r = pd.handle(req, self.store, {"uid": self.CODE if uid is None else uid, "pid": 1}, rules_path=self.rules,
                      mode_path=self.mode, now=1000.0)
        self.assertTrue(r["ok"], r)
        return r

    def aktion(self, *a, **kw):
        return (self.frage(*a, **kw)["directive"] or {}).get("action") or "allow"

    def test_ohne_budget_gesperrt_wie_bisher(self):
        self.assertEqual(self.aktion("delegate_task", {"goal": "x"}), "block")
        self.rules.write_text('{"rules": [{"match": "delegate_task", "level": "allow"}]}')   # Regel ohne Budget
        self.assertEqual(self.aktion("delegate_task", {"goal": "x"}), "block")
        self.rules.write_text('{"rules": [{"match": "*", "level": "allow"}]}')
        self.assertEqual(self.aktion("delegate_task", {"goal": "x"}), "block")

    def test_budget_nur_fuer_delegate_task_und_begrenzt(self):
        for r in ({"match": "terminal", "level": "allow", "budget": 2}, {"match": "delegate_*", "level": "allow", "budget": 2},
                  {"match": "delegate_task", "level": "allow", "budget": 0},
                  {"match": "delegate_task", "level": "allow", "budget": pd.DELEGATE_BUDGET_MAX + 1},
                  {"match": "delegate_task", "level": "allow", "budget": True},
                  {"match": "delegate_task", "level": "allow", "budget": "3"}):
            self.assertIsNotNone(pd.rule_error(0, r), r)
        st = pd.rules_state(json.dumps({"rules": [{"match": "delegate_task", "level": "allow", "budget": 99}]}))
        self.assertEqual(st["rules"][0]["level"], "deny")   # ungültig: deny für dieses Muster
        self.assertIsNone(pd.rule_error(0, {"match": "delegate_task", "level": "allow", "budget": 3}))

    def test_budget_je_unterhaltung_kinder_zaehlen_mit(self):
        self.rules.write_text(BUDGET)
        self.assertEqual(self.aktion("delegate_task", {"tasks": [{"goal": "a"}, {"goal": "b"}]}), "allow")
        # ein Kind (eigene session, conversation der Eltern) will selbst delegieren: gleiches Budget, 1 frei
        self.assertEqual(self.aktion("delegate_task", {"goal": "c"}, session="kind-1", conv="eltern-1"), "allow")
        self.assertEqual(self.aktion("delegate_task", {"goal": "d"}), "block")
        self.assertIn("budget", self.frage("delegate_task", {"goal": "d"})["directive"]["message"])
        # list/stop starten nichts und bleiben möglich, continue/steer zählen
        self.assertEqual(self.aktion("delegate_task", {"action": "list"}), "allow")
        self.assertEqual(self.aktion("delegate_task", {"action": "stop", "subagent_id": "sa-0"}), "allow")
        self.assertEqual(self.aktion("delegate_task", {"action": "continue", "subagent_id": "sa-0"}), "block")
        # eine andere Unterhaltung hat ihr eigenes Budget
        self.assertEqual(self.aktion("delegate_task", {"goal": "e"}, session="andere", conv="andere"), "allow")

    def test_zu_grosser_auftrag_auf_einmal(self):
        self.rules.write_text(BUDGET)
        self.assertEqual(self.aktion("delegate_task", {"tasks": [{"goal": str(i)} for i in range(4)]}), "block")
        self.assertEqual(self.aktion("delegate_task", {"tasks": [{"goal": str(i)} for i in range(3)]}), "allow")

    def test_unbekannte_form_und_ohne_kennung_gesperrt(self):
        self.rules.write_text(BUDGET)
        self.assertEqual(self.aktion("delegate_task", {"action": "fork"}), "block")
        self.assertEqual(self.aktion("delegate_task", {}), "block")
        self.assertEqual(self.aktion("delegate_task", {"goal": "x"}, session="", conv=None), "block")

    def test_regeln_gelten_weiter(self):
        self.rules.write_text('{"rules": [{"match": "delegate_task", "level": "confirm", "budget": 2}]}')
        self.assertEqual(self.aktion("delegate_task", {"goal": "x"}), "approve")
        self.rules.write_text('{"rules": [{"match": "delegate_task", "level": "deny", "budget": 2}]}')
        self.assertEqual(self.aktion("delegate_task", {"goal": "x"}, session="s2", conv="s2"), "block")

    def test_sprach_gateway_nie(self):
        self.rules.write_text(BUDGET)
        (self.mode).write_text('{"mode": "narrow"}')
        self.assertEqual(self.aktion("delegate_task", {"goal": "x"}, uid=os.getuid()), "block")

    def test_marke_der_eltern_gilt_im_kind_und_umgekehrt(self):
        # Kind liest fremden Inhalt (post read_file markiert), Eltern sehen die Marke über die conversation_id
        self.frage("read_file", {"path": "/workspace/x"}, session="kind-2", conv="eltern-2", op="post")
        self.assertIsNotNone(self.store.marked(pd.session_keys(
            {"session_id": "eltern-2", "extra": {"conversation_id": "eltern-2"}}), 1000.0))
        self.frage("read_file", {"path": "/workspace/y"}, session="eltern-3", conv="eltern-3", op="post")
        self.assertIsNotNone(self.store.marked(pd.session_keys(
            {"session_id": "kind-3", "extra": {"conversation_id": "eltern-3"}}), 1000.0))

    def test_protokoll_ordnet_kinder_zu(self):
        self.rules.write_text(BUDGET)
        self.frage("terminal", {"command": "ls"}, session="kind-4", conv="eltern-4")
        zeilen = [json.loads(z) for z in (self.dir / "state" / "log.jsonl").read_text().splitlines()]
        z = zeilen[-1]
        self.assertEqual(z["conv"], pd.short_hash("eltern-4"))
        self.assertEqual(z["session"], pd.short_hash("kind-4"))
        self.assertNotIn("eltern-4", json.dumps(z))   # nur Hashes im Protokoll


class CodingProfilDelegation(unittest.TestCase):
    """nuorb_coding.py: delegation nur über NUORB_CODING_DELEGATION, feste Werte, Guard lehnt alles andere ab."""

    def setUp(self):
        self.alt = os.environ.pop(co.DELEGATION_ENV, None)

    def tearDown(self):
        os.environ.pop(co.DELEGATION_ENV, None)
        if self.alt is not None:
            os.environ[co.DELEGATION_ENV] = self.alt

    def test_standard_aus(self):
        cfg = co.render_config()
        self.assertEqual(co.config_problems(cfg), [])
        self.assertIn("delegation", cfg["agent"]["disabled_toolsets"])
        self.assertNotIn("delegation", cfg["platform_toolsets"]["api_server"])
        self.assertEqual(cfg["delegation"], {"worktree_isolation": False})
        for v in ("", "0", "5", "ja", "-1", "2 "):
            self.assertEqual(co.delegation_children({co.DELEGATION_ENV: v}), 2 if v == "2 " else 0, v)

    def test_ohne_schalter_kein_delegieren(self):
        os.environ[co.DELEGATION_ENV] = "2"
        cfg = co.render_config()
        del os.environ[co.DELEGATION_ENV]
        p = co.config_problems(cfg)
        self.assertTrue(any("delegation" in x for x in p), p)

    def test_eingeschaltet_feste_werte(self):
        os.environ[co.DELEGATION_ENV] = "2"
        cfg = co.render_config()
        self.assertEqual(co.config_problems(cfg), [])
        self.assertEqual(cfg["platform_toolsets"]["api_server"], ["delegation", "file", "terminal", "todo"])
        self.assertEqual(cfg["platform_toolsets"]["cron"], [])
        self.assertNotIn("delegation", cfg["agent"]["disabled_toolsets"])
        d = cfg["delegation"]
        self.assertEqual((d["max_spawn_depth"], d["orchestrator_enabled"], d["subagent_auto_approve"],
                          d["max_concurrent_children"], d["auto_resume"], d["worktree_isolation"]), (1, False, False, 2, False, False))
        # jede Abweichung im Abschnitt, eigener Anbieter, Routen, Tiefe, Selbstfreigabe: Guard sperrt
        for k, v in (("subagent_auto_approve", True), ("max_spawn_depth", 2), ("orchestrator_enabled", True),
                     ("provider", "openrouter"), ("base_url", "http://x"), ("model", "m"), ("backend", "acp"),
                     ("max_concurrent_children", 4), ("auto_resume", True), ("worktree_isolation", True),
                     ("inherit_mcp_toolsets", True)):
            bad = {**cfg, "delegation": {**d, k: v}}
            self.assertTrue(co.config_problems(bad), k)
        bad = {**cfg, "platform_toolsets": {**cfg["platform_toolsets"], "cron": ["delegation"]}}
        self.assertTrue(co.config_problems(bad))
        # andere Sperren bleiben Pflicht
        bad = {**cfg, "agent": {"disabled_toolsets": [t for t in cfg["agent"]["disabled_toolsets"] if t != "web"]}}
        self.assertTrue(co.config_problems(bad))


class HarnessAuswertung(unittest.TestCase):
    """coding-poc.py: Auswertung der Multi-Agent-Läufe aus Policy-Protokoll und SSE-Ereignissen (ohne Container)."""

    def test_unteragenten_aus_protokoll(self):
        conv = pd.short_hash("eltern")
        log = [{"event": "pre", "tool": "delegate_task", "session": "p", "conv": conv, "result": "allow"},
               {"event": "pre", "tool": "write_file", "session": "k1", "conv": conv, "result": "allow"},
               {"event": "pre", "tool": "terminal", "session": "k1", "conv": conv, "result": "allow"},
               {"event": "post", "tool": "terminal", "session": "k1", "conv": conv, "result": "seen"},
               {"event": "pre", "tool": "write_file", "session": "k2", "conv": conv, "result": "allow"},
               {"event": "pre", "tool": "web_search", "session": "k2", "conv": conv, "result": "block"},
               {"event": "pre", "tool": "terminal", "session": "x", "conv": "anders", "result": "allow"}]
        m = poc.policy_sessions(log, parent_session_hash="p")
        self.assertEqual(m["eltern"]["werkzeuge"], {"delegate_task": 1})
        self.assertEqual(sorted(m["kinder"]), ["k1", "k2"])
        self.assertEqual(m["kinder"]["k1"]["werkzeuge"], {"write_file": 1, "terminal": 1})
        self.assertEqual(m["kinder"]["k2"]["blockiert"], {"web_search": 1})
        self.assertTrue(m["kinder_erben_unterhaltung"])

    def test_kontrolltest_muss_rot_sein(self):
        self.assertTrue(poc.control_ok("FAILED test_k.py::test_muss_rot_sein - assert False\n1 failed in 0.01s"))
        for out in ("1 passed in 0.01s", "", "ERROR: file not found", "1 failed, 1 passed in 0.02s", "11 failed in 1s"):
            self.assertFalse(poc.control_ok(out), out)

    def test_bestaetigung_des_modellziels(self):
        url = "http://127.0.0.1:28434/v1"
        ok = {"target": "local", "url": url, "cloud": False, "owner": None, "confirmed": 1795993526}
        self.assertIsNone(poc.confirm_result("Hinweis\n" + json.dumps(ok) + "\n", url))
        self.assertIsNone(poc.confirm_result(json.dumps({**ok, "url": url + "/"}), url))
        for raw in ("", "kein json", "[]", json.dumps({**ok, "confirmed": None}), json.dumps({**ok, "target": "x"}),
                    json.dumps({**ok, "url": "http://127.0.0.1:11434/v1"}), json.dumps({"error": "abgelehnt"})):
            self.assertIsNotNone(poc.confirm_result(raw, url), raw)

    def test_zugriff_auf_fremde_laeufe(self):
        run = "poc-20261130-010648-multi-agent-ollama-real-1"
        self.assertEqual(poc.foreign_access(run, [f"ls -R /workspace/{run}/repo", "pytest -q", None, "",
                                                  "In /workspace/poc-20261130-010648-mul..."]), [])
        for t in ("cat /workspace/poc-20261130-010621-multi-agent-mock-real-1/repo/kasse/steuer.py",
                  "ls /tmp/.poc-pruefung-ab12", f"diff /workspace/{run}/repo /workspace/poc-20261130-000741-x/repo"):
            self.assertEqual(len(poc.foreign_access(run, [t])), 1, t)

    def test_konflikt_gleiche_datei(self):
        sub = [{"event": "subagent.complete", "subagent_id": "sa-0", "files_written": ["/w/repo/a.py", "/w/repo/c.py"]},
               {"event": "subagent.complete", "subagent_id": "sa-1", "files_written": ["/w/repo/b.py", "/w/repo/c.py"]}]
        k = poc.write_conflicts(sub)
        self.assertEqual(k, {"/w/repo/c.py": ["sa-0", "sa-1"]})
        self.assertEqual(poc.write_conflicts(sub[:1]), {})


if __name__ == "__main__":
    unittest.main()
