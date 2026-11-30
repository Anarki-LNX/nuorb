"""Unit-Tests für den Policy-Dienst (v0.7.8, H1/H3/M2/M3/M4): docker/app/nuorb_policyd.py.

Die Entscheidungen sind reine Funktionen (decide, rules_state, home_targets) und werden ohne Socket geprüft. Dazu
handle() mit Zustand in einem Temp-Ordner und ein echter Dienst auf einem Unix-Socket mit dem Client nuorb_policy.py.
"""
from __future__ import annotations

import ipaddress
import json
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path

from _lade import APP, lade, temp_ordner

T = temp_ordner("policyd")
SOCK_DIR = Path(tempfile.mkdtemp(prefix="np", dir=os.environ.get("NUORB_TEST_TMP")))   # kurzer Pfad (108 Zeichen)
ENV = {"HERMES_HOME": str(T), "NUORB_POLICY_RULES": str(T / "pol/rules.json"), "NUORB_POLICY_STATE": str(T / "pol/state"),
       "NUORB_POLICY_SOCKET": str(SOCK_DIR / "s")}
pd = lade("nuorb_policyd_test", APP / "nuorb_policyd.py", ENV)
cl = lade("nuorb_policy_client_test", APP / "nuorb_policy.py", ENV)

NO_RULES = pd.rules_state(None)


def fake_resolver(host):
    ip = pd.parse_ip(host)
    if ip is not None:
        return (ip,)
    return {"localhost": (ipaddress.ip_address("127.0.0.1"),), "router.example": (ipaddress.ip_address("192.168.1.50"),),
            "rebind.example": (ipaddress.ip_address("127.0.0.1"),)}.get(host, (ipaddress.ip_address("93.184.215.14"),))


def entscheide(tool, args=None, *, session="api-1", event="pre", rules=NO_RULES, mode="narrow", mark=None,
               targets=frozenset(), extra=None):
    payload = {"tool_name": tool, "tool_input": args or {}, "session_id": session, "extra": extra or {}}
    return pd.decide(event, payload, rules=rules, mode=mode, mark=mark, targets=set(targets), now_ns=1,
                     resolver=fake_resolver)


def aktion(d):
    return (d["directive"] or {}).get("action")


class Klassen(unittest.TestCase):
    def test_unbekannte_werkzeuge_haben_wirkung_und_markieren(self):   # Default-deny
        self.assertTrue(pd.is_effect("plugin_neu"))
        self.assertTrue(pd.is_source("plugin_neu", {}))
        self.assertFalse(pd.is_effect("web_search"))
        self.assertFalse(pd.is_effect("mcp__smarthome__geraete"))
        self.assertTrue(pd.is_effect("mcp__fremd__lesen"))

    def test_quellen_fremder_inhalte(self):   # M2
        for tool in ("web_search", "web_extract", "read_file", "search_files", "vision_analyze", "session_search",
                     "browser_exec", "delegate_task", "mcp__fremd__x", "manage_connections", "connectors__gh__issues"):
            self.assertTrue(pd.is_source(tool, {}), tool)
        for tool in ("memory", "todo_list", "skills_list", "mcp__smarthome__geraete", "mcp__wetter__wetter",
                     "mcp__smarthome_schalten__schalten", "mcp__nuorb__name_setzen", "write_file"):
            self.assertFalse(pd.is_source(tool, {}), tool)

    def test_shell_ausgabe_ist_unklarer_herkunft(self):   # M30-01: terminal liest Dateien (cat), also fremd
        for mode in (None, "narrow", "extended", "coding"):
            for tool in ("terminal", "process_manage", "execute_code"):
                self.assertTrue(pd.is_source(tool, {"command": "cat README.md"}, mode), (tool, mode))

    def test_coding_repo_inhalte_immer_fremd(self):   # A13-02
        for tool in ("read_file", "search_files", "terminal", "patch", "write_file", "process_manage"):
            self.assertTrue(pd.is_source(tool, {}, "coding"), tool)
        for tool in ("todo", "todo_list", "clarify", "tool_search", "tool_describe"):
            self.assertFalse(pd.is_source(tool, {}, "coding"), tool)
        # außerhalb von coding bleibt die bisherige Einteilung (keine Änderung für patch/write_file im Sprachprofil)
        self.assertFalse(pd.is_source("patch", {}, "extended"))
        self.assertFalse(pd.is_source("write_file", {}))

    def test_skill_view_nur_fremde_skills(self):
        self.assertTrue(pd.is_source("skill_view", {"name": "irgendwas-vom-hub"}))
        self.assertFalse(pd.is_source("skill_view", {"name": "wetter"}))

    def test_cronjob_run_und_list_bringen_fremde_ausgaben(self):
        self.assertTrue(pd.is_source("cronjob_manage", {"action": "run", "job_id": "a"}))
        self.assertTrue(pd.is_source("cronjob_manage", {"action": "list"}))
        self.assertFalse(pd.is_source("cronjob_manage", {"action": "create"}))


class Entscheidung(unittest.TestCase):
    def test_ohne_marke_keine_karte(self):
        self.assertIsNone(aktion(entscheide("mcp__smarthome_schalten__schalten", {"name": "Licht"})))
        self.assertIsNone(aktion(entscheide("cronjob_manage", {"action": "create", "prompt": "x", "schedule": "1h"})))

    def test_nach_fremdem_inhalt_karte(self):
        d = entscheide("memory", {"action": "add"}, mark={"tool": "web_extract"})
        self.assertEqual(aktion(d), "approve")
        self.assertIn("web_extract", d["directive"]["message"])
        self.assertNotEqual(d["directive"]["rule_key"], "memory")   # kein „immer erlauben“

    def test_lesende_werkzeuge_markieren_schon_vor_der_ausfuehrung(self):   # M2: post darf ausfallen
        d = entscheide("web_extract", {"urls": ["https://example.org"]})
        self.assertIsNone(aktion(d))
        self.assertTrue(d["set_mark"])
        self.assertFalse(entscheide("todo_list")["set_mark"])

    def test_eng_sperrt_terminal_und_co_unabhaengig_von_regeln(self):   # H1 zweite Schicht
        allow_all = pd.rules_state(json.dumps({"rules": [{"match": "*", "level": "allow"}]}))
        for tool in ("terminal", "execute_code", "write_file", "browser_exec", "delegate_task", "read_file",
                     "computer_use", "kanban_create"):
            self.assertEqual(aktion(entscheide(tool, rules=allow_all)), "block", tool)
            self.assertNotEqual(aktion(entscheide(tool, rules=allow_all, mode="extended")), "block", tool)

    def test_erweitert_terminal_markiert_danach_karte(self):   # M30-01, Nutzerfluss im erweiterten Modus
        d = entscheide("terminal", {"command": "cat notizen.txt"}, mode="extended")
        self.assertIsNone(aktion(d))                                       # erster Befehl ohne Karte
        self.assertTrue(d["set_mark"])                                     # markiert vor der Ausführung
        self.assertTrue(entscheide("terminal", {"command": "ls"}, mode="extended", event="post")["set_mark"])
        mark = {"tool": "terminal"}
        for tool, args in (("terminal", {"command": "ls"}), ("memory", {"action": "add"}),
                           ("mcp__smarthome_schalten__schalten", {"name": "Licht"}), ("write_file", {"path": "x"})):
            d = entscheide(tool, args, mode="extended", mark=mark)
            self.assertEqual(aktion(d), "approve", tool)
            self.assertIn("terminal", d["directive"]["message"])
        # Regel terminal allow: Shell ohne Karte, Marke bleibt, andere Wirkung fragt weiter nach
        r = pd.rules_state(json.dumps({"rules": [{"match": "terminal", "level": "allow"}]}))
        d = entscheide("terminal", {"command": "ls"}, rules=r, mode="extended", mark=mark)
        self.assertIsNone(aktion(d))
        self.assertTrue(d["set_mark"])
        self.assertEqual(aktion(entscheide("memory", {"action": "add"}, rules=r, mode="extended", mark=mark)), "approve")
        # unbeaufsichtigt: keine Karte möglich, also gesperrt
        self.assertEqual(aktion(entscheide("memory", {"action": "add"}, session="cron_j_1", mode="extended")), "block")

    def test_unbekannter_modus_ist_eng(self):
        self.assertEqual(aktion(entscheide("terminal", {"command": "ls"}, mode="kaputt")), "block")

    def test_eigene_skills_nicht_aenderbar(self):
        d = entscheide("skill_manage", {"operations": [{"action": "patch", "name": "smarthome", "content": "x"}]})
        self.assertEqual(aktion(d), "block")
        self.assertIsNone(aktion(entscheide("skill_manage", {"operations": [{"action": "create", "name": "neu", "content": "x"}]})))

    def test_payload_ohne_werkzeug_wird_blockiert(self):
        self.assertEqual(aktion(pd.decide("pre", {}, rules=NO_RULES, mode="narrow", mark=None, targets=set(), now_ns=1)),
                         "block")

    def test_zeitlimit(self):
        r = pd.rules_state(json.dumps({"rules": [{"match": "terminal", "level": "allow", "timeout": 30}]}))
        d = entscheide("terminal", {"command": "sleep 1", "timeout": 600}, rules=r, mode="extended")
        self.assertEqual(d["directive"], {"action": "modify", "args": {"command": "sleep 1", "timeout": 30}})
        self.assertIsNone(aktion(entscheide("terminal", {"command": "sleep 1", "timeout": 5}, rules=r, mode="extended")))


class Unbeaufsichtigt(unittest.TestCase):
    """Cron, Kanban, ohne Sitzung: niemand kann eine Karte beantworten, confirm wird zu Ablehnung."""

    def test_erkennung(self):
        self.assertEqual(pd.unattended({"session_id": "cron_abc_20261129_070000"}), "cron run")
        self.assertEqual(pd.unattended({"session_id": ""}), "no session")
        self.assertEqual(pd.unattended({"session_id": "x", "extra": {"kanban_task_id": "t1"}}), "kanban worker")
        self.assertIsNone(pd.unattended({"session_id": "nuorb-ui-20261129-0700-abc123"}))

    def test_confirm_wird_ablehnung(self):
        r = pd.rules_state(json.dumps({"rules": [{"match": "mcp__smarthome_schalten__*", "level": "confirm"}]}))
        d = entscheide("mcp__smarthome_schalten__schalten", rules=r, session="cron_job1_20261129_070000")
        self.assertEqual(aktion(d), "block")
        self.assertIn("nobody is present", d["directive"]["message"])

    def test_wirkung_gilt_unbeaufsichtigt_als_nach_fremdem_inhalt(self):
        # Der Auftrag eines Jobs kann fremden Text tragen (context_from, Skript-Ausgabe), ohne Werkzeugaufruf
        self.assertEqual(aktion(entscheide("memory", {"action": "add"}, session="cron_j_1")), "block")
        self.assertIsNone(aktion(entscheide("memory", {"action": "add"}, session="nuorb-ui-1")))
        self.assertIsNone(aktion(entscheide("web_search", {"query": "x"}, session="cron_j_1")))   # lesen bleibt

    def test_ausdrueckliches_allow_gilt_auch_unbeaufsichtigt(self):
        r = pd.rules_state(json.dumps({"rules": [{"match": "memory", "level": "allow"}]}))
        self.assertIsNone(aktion(entscheide("memory", rules=r, session="cron_j_1")))

    def test_kaputte_regeln_unbeaufsichtigt_ablehnung(self):
        self.assertEqual(aktion(entscheide("cronjob_manage", {"action": "pause"}, rules=pd.rules_state("{kaputt"),
                                           session="")), "block")


class CronJobs(unittest.TestCase):
    """H1: cronjob_manage mit Skript, no_agent, Monitor-Skript, workdir oder zusätzlichen Toolsets."""

    def test_eng_abgelehnt(self):
        for args in ({"action": "create", "schedule": "1h", "prompt": "x", "enabled_toolsets": ["terminal"]},
                     {"action": "create", "schedule": "1h", "script": "a.sh", "no_agent": True},
                     {"action": "update", "job_id": "j", "workdir": "/opt/data"},
                     {"action": "create", "schedule": "1h", "prompt": "x", "monitor": "check.py"},
                     {"action": "create", "schedule": "1h", "prompt": "x", "enabled_toolsets": ["hermes-cli"]}):
            self.assertEqual(aktion(entscheide("cronjob_manage", args)), "block", args)

    def test_eng_harmlose_jobs_frei(self):
        for args in ({"action": "create", "schedule": "every day at 7am", "prompt": "Wetter"},
                     {"action": "create", "schedule": "1h", "prompt": "x", "enabled_toolsets": ["web"]},
                     {"action": "create", "schedule": "1h", "prompt": "x", "monitor": "https://example.org/feed"},
                     {"action": "pause", "job_id": "j"}):
            self.assertIsNone(aktion(entscheide("cronjob_manage", args)), args)

    def test_erweitert_immer_mit_karte(self):
        d = entscheide("cronjob_manage", {"action": "create", "schedule": "1h", "script": "a.sh"}, mode="extended")
        self.assertEqual(aktion(d), "approve")
        self.assertIn("script", d["directive"]["message"])


class Regeln(unittest.TestCase):
    """M3: Fehler in rules.json führen nie zu „allow“ für Werkzeuge mit Wirkung."""

    def test_fehlende_datei_standards(self):
        st = pd.rules_state(None)
        self.assertEqual((st["status"], st["degraded"]), ("missing", False))
        self.assertIsNone(aktion(entscheide("memory", rules=st)))

    def test_json_ohne_parserfehler_ist_auch_kaputt(self):
        # CI-Auswertung 30.11.: ein einfacher ValueError (zu lange Zahl) hat kein .msg, RecursionError ist kein ValueError
        for text in ('{"rules": [], "x": ' + "9" * 5000 + "}", "[" * 200_000, '{"rules": ' + "[" * 200_000):
            with self.subTest(text=text[:20]):
                st = pd.rules_state(text)
                self.assertEqual((st["status"], st["degraded"], st["rules"]), ("broken", True, []))

    def test_kaputtes_json_alles_mit_wirkung_bestaetigen(self):
        st = pd.rules_state("{kaputt")
        self.assertTrue(st["degraded"])
        self.assertEqual(aktion(entscheide("memory", rules=st)), "approve")
        self.assertEqual(aktion(entscheide("mcp__smarthome_schalten__schalten", rules=st)), "approve")
        self.assertIsNone(aktion(entscheide("web_search", rules=st)))   # lesen bleibt erlaubt

    def test_falsche_form(self):
        for text in ("[]", '{"rules": "alles"}', "null"):
            self.assertTrue(pd.rules_state(text)["degraded"], text)

    def test_ungueltige_regel_bleibt_deny_fuer_ihr_muster(self):
        st = pd.rules_state(json.dumps({"rules": [{"match": "memory", "level": "verbieten"},
                                                  {"match": "web_search", "level": "deny"}]}))
        self.assertEqual(st["status"], "partial")
        self.assertFalse(st["degraded"])
        self.assertEqual(aktion(entscheide("memory", rules=st)), "block")
        self.assertEqual(aktion(entscheide("web_search", rules=st)), "block")
        self.assertIsNone(aktion(entscheide("todo_list", rules=st)))
        self.assertIn("invalid rules act as deny", st["problem"])

    def test_ungueltige_regel_ohne_muster_macht_vorsichtig(self):
        st = pd.rules_state(json.dumps({"rules": [{"level": "deny"}, {"match": "memory", "level": "allow"}]}))
        self.assertTrue(st["degraded"])
        self.assertEqual(aktion(entscheide("memory", rules=st)), "approve")   # allow für Wirkung gilt nicht mehr

    def test_reihenfolge_bleibt(self):
        st = pd.rules_state(json.dumps({"rules": [{"match": "mcp__fremd__harmlos", "level": "allow"},
                                                  {"match": "mcp__fremd__*", "level": "deny"}]}))
        self.assertIsNone(aktion(entscheide("mcp__fremd__harmlos", rules=st)))
        self.assertEqual(aktion(entscheide("mcp__fremd__anderes", rules=st)), "block")

    def test_outside_markiert(self):
        st = pd.rules_state(json.dumps({"rules": [{"match": "mcp__smarthome__geraete", "level": "allow", "outside": True}]}))
        self.assertTrue(entscheide("mcp__smarthome__geraete", rules=st)["set_mark"])

    def test_admin_pruefung_wie_bisher(self):
        _, err = pd.parse_rules({"rules": [{"match": "x", "level": "allow", "timeout": 0}, {"match": "y", "level": "allow", "foo": 1}]})
        self.assertEqual(len(err), 2)
        rules, err = pd.parse_rules({"rules": [{"match": "x", "level": "confirm", "timeout": 60, "note": "ok"}]})
        self.assertEqual((len(rules), err), (1, []))


class Heimnetz(unittest.TestCase):
    """M4: Normalisierung mit ipaddress statt Textsuche. Nur eine Zusatzschicht (siehe Kommentar im Dienst)."""

    ALLOWED = {("192.168.1.50", 11434), ("127.0.0.1", 18434)}

    def ziele(self, text, shell=True):
        return pd.home_targets(text, self.ALLOWED, shell=shell, resolver=fake_resolver)

    def test_adressformen(self):
        for cmd in ("curl http://127.1:8642/", "curl http://0x7f000001/", "curl http://2130706433/",
                    "curl http://0177.0.0.1/", "curl http://0x7f.1/", "curl http://[::1]:8443/",
                    "curl http://[::ffff:127.0.0.1]/", "curl http://[::ffff:7f00:1]/", "curl http://[fe80::1%25eth0]/",
                    "curl http://[fd00::5]/", "curl http://169.254.169.254/latest/meta-data/",
                    "curl http://localhost:8642/v1/runs", "curl http://homeassistant.local:8123",
                    "curl http://rebind.example/", "curl http://router.example:22/", "curl http://[64:ff9b::7f00:1]/",
                    "curl http://[2002:7f00:1::]/", "curl http://100.64.1.2/", "curl http://0.0.0.0:8642/",
                    "nc 127.1 8642", "ping 0x7f000001", "curl 2130706433", "wget 172.16.0.5", "nc ::1 8642",
                    "curl 127.0.0.1:8444", "ssh fritz.box", "curl [::1]:8642"):
            self.assertTrue(self.ziele(cmd), cmd)

    def test_eingetragene_ziele_frei(self):
        self.assertEqual(self.ziele("curl http://192.168.1.50:11434/api/tags"), [])
        self.assertEqual(self.ziele("curl http://127.0.0.1:18434/v1/models"), [])
        self.assertEqual(self.ziele("ping 192.168.1.50"), [])   # ohne Port: Host steht in der Konfiguration

    def test_eingetragene_loopback_gibt_nicht_den_container_frei(self):
        self.assertTrue(self.ziele("curl http://127.0.0.1:8642/v1/runs"))
        self.assertTrue(self.ziele("curl 127.0.0.1"))
        self.assertTrue(self.ziele("curl http://192.168.1.50:22/"))

    def test_interne_dienste_nie_freigebbar(self):
        erlaubt = {("127.0.0.1", 8642)}
        self.assertTrue(pd.home_targets("curl http://127.0.0.1:8642/v1/runs", erlaubt, resolver=fake_resolver))
        self.assertTrue(pd.home_targets("curl http://169.254.169.254/", {("169.254.169.254", 80)}, resolver=fake_resolver))

    def test_coding_gateway_und_stt_router_nie_freigebbar(self):
        # Review Gate D G8: auch eingetragen bleiben Coding-Gateway (8643) und STT-Router (8178) gesperrt
        for port in (8643, 8178):
            self.assertIn(port, pd.PROTECTED_PORTS)
            for host in ("127.0.0.1", "localhost"):
                erlaubt = {(host, port)}
                self.assertTrue(pd.home_targets(f"curl http://{host}:{port}/v1/runs", erlaubt, resolver=fake_resolver),
                                (host, port))

    def test_keine_fehlalarme_in_code_und_shell(self):
        for text in ("sleep 10", "x = a[::2] + b[1::2]", "ratio = 0.5", "mask = 0x10", "timeout 60",
                     "python3 -c 'print(1.5)'", "version 1.2.3", "echo 12:30", "std::cout << 1", "sleep 10.5",
                     "curl https://93.184.215.14/", "curl https://example.org/a?b=1", "head -c 4096 f.txt"):
            self.assertEqual(self.ziele(text, shell=False), [], text)
        self.assertEqual(self.ziele("sleep 10.5"), [])

    def test_parser(self):
        self.assertEqual(str(pd.parse_ipv4_loose("127.1")), "127.0.0.1")
        self.assertEqual(str(pd.parse_ipv4_loose("0x7f.0.0.1")), "127.0.0.1")
        self.assertEqual(str(pd.parse_ipv4_loose("017700000001")), "127.0.0.1")
        self.assertEqual(str(pd.parse_ipv4_loose("172.1048581")), "172.16.0.5")
        self.assertIsNone(pd.parse_ipv4_loose("256.1.1.1"))
        self.assertIsNone(pd.parse_ipv4_loose("1.2.3.4.5"))
        self.assertIsNone(pd.parse_ipv4_loose("08.1"))
        self.assertTrue(pd.internal_ip(ipaddress.ip_address("::ffff:192.168.1.50")))
        self.assertFalse(pd.internal_ip(ipaddress.ip_address("2606:4700::1111")))

    def test_python_und_browser(self):
        d = entscheide("execute_code", {"code": "import urllib.request; urllib.request.urlopen('http://0x7f000001:8642')"},
                       mode="extended")
        self.assertEqual(aktion(d), "block")
        self.assertEqual(aktion(entscheide("browser_exec", {"code": "goto('http://172.16.0.6/admin')"}, mode="extended")),
                         "block")
        self.assertIsNone(aktion(entscheide("web_search", {"query": "127.0.0.1 router"})))   # web_* prüft Hermes selbst

    def test_allow_regel_hebt_heimnetz_sperre_nicht_auf(self):
        r = pd.rules_state(json.dumps({"rules": [{"match": "terminal", "level": "allow"}]}))
        self.assertEqual(aktion(entscheide("terminal", {"command": "curl http://127.1:8642"}, rules=r, mode="extended")),
                         "block")


class Vererbung(unittest.TestCase):
    """M2: Unteragenten (delegate_task) tragen die conversation_id der Eltern."""

    def test_schluessel(self):
        keys = pd.session_keys({"session_id": "kind-1", "extra": {"conversation_id": "eltern-0"}})
        self.assertEqual(keys, ["kind-1", "eltern-0"])
        self.assertEqual(pd.session_keys({"session_id": "a", "extra": {"conversation_id": "a"}}), ["a"])


class Dienst(unittest.TestCase):
    """handle() mit echtem Zustand im Temp-Ordner (ohne Socket)."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="state-", dir=T))
        self.store = pd.Store(self.dir / "state")
        self.store.prepare()
        self.rules = self.dir / "rules.json"
        self.mode = self.dir / "mode.json"

    def frage(self, op, tool, args=None, session="api-1", extra=None, now=1000.0):
        req = {"op": op, "payload": {"tool_name": tool, "tool_input": args or {}, "session_id": session,
                                     "extra": extra or {}}}
        return pd.handle(req, self.store, rules_path=self.rules, mode_path=self.mode, now=now)

    DENY = '{"rules": [{"match": "web_search", "level": "deny"}]}'

    def neu_fragen(self, store, tool, session):
        return pd.handle({"op": "pre", "payload": {"tool_name": tool, "tool_input": {}, "session_id": session}},
                         store, rules_path=self.rules, mode_path=self.mode, now=1000.0)

    def test_letzter_gueltiger_stand_deny_bleibt_bei_kaputter_datei(self):   # A8-Rest
        self.rules.write_text(self.DENY)
        self.assertEqual(self.frage("pre", "web_search")["directive"]["action"], "block")
        self.rules.write_text("{kaputt")
        self.assertEqual(self.frage("pre", "web_search", session="s2")["directive"]["action"], "block")
        # degraded wie bisher: Wirkung braucht Bestätigung
        self.assertEqual(self.frage("pre", "memory", {"action": "add"}, session="s3")["directive"]["action"], "approve")
        self.assertIsNone(self.frage("pre", "web_extract", session="s4")["directive"])   # andere lesende Werkzeuge frei

    def test_fuer_hermes_schreibbar_deny_bleibt(self):
        self.rules.write_text(self.DENY)
        self.frage("pre", "web_search")
        self.rules.write_text('{"rules": []}')
        os.chmod(self.rules, 0o666)   # world-writable gilt als für hermes schreibbar
        self.assertEqual(self.frage("pre", "web_search", session="s2")["directive"]["action"], "block")

    def test_teilweise_kaputt_deny_bleibt(self):   # Zusatz: partial mit degraded (Regel ohne lesbares match)
        self.rules.write_text(self.DENY)
        self.frage("pre", "web_search")
        self.rules.write_text('{"rules": [{"level": "allow"}, {"match": "todo_*", "level": "deny"}]}')
        self.assertEqual(self.frage("pre", "web_search", session="s2")["directive"]["action"], "block")
        self.assertEqual(self.frage("pre", "todo_list", session="s3")["directive"]["action"], "block")   # lesbare bleibt

    def test_ohne_gueltigen_stand_wie_bisher(self):
        self.rules.write_text("{kaputt")
        self.assertIsNone(self.frage("pre", "web_search")["directive"])
        self.assertEqual(self.frage("pre", "memory", {"action": "add"}, session="s2")["directive"]["action"], "approve")

    def test_neustart_mit_kaputter_datei_und_kopie(self):
        self.rules.write_text(self.DENY)
        self.frage("pre", "web_search")
        self.assertTrue((self.dir / "state/rules-lkg.json").exists())
        self.rules.write_text("{kaputt")
        neu = pd.Store(self.dir / "state")   # neuer Dienstprozess
        self.assertEqual(self.neu_fragen(neu, "web_search", "n1")["directive"]["action"], "block")

    def test_kopie_fuer_hermes_schreibbar_zaehlt_nicht(self):
        self.rules.write_text(self.DENY)
        self.frage("pre", "web_search")
        os.chmod(self.dir / "state/rules-lkg.json", 0o666)
        self.rules.write_text("{kaputt")
        neu = pd.Store(self.dir / "state")
        self.assertIsNone(self.neu_fragen(neu, "web_search", "n1")["directive"])

    def test_marke_im_pre_gilt_fuer_die_naechste_wirkung(self):
        self.assertEqual(self.frage("pre", "web_extract")["directive"], None)
        self.assertEqual(self.frage("pre", "memory", {"action": "add"})["directive"]["action"], "approve")
        self.assertIsNone(self.frage("pre", "memory", {"action": "add"}, session="andere")["directive"])

    def test_post_markiert_auch(self):
        self.frage("post", "session_search", session="p1")
        self.assertEqual(self.frage("pre", "memory", session="p1")["directive"]["action"], "approve")

    def test_kind_erbt_marke_der_eltern_und_umgekehrt(self):
        self.frage("pre", "web_search", session="eltern", extra={"conversation_id": "eltern"})
        d = self.frage("pre", "memory", session="kind", extra={"conversation_id": "eltern"})
        self.assertEqual(d["directive"]["action"], "approve")
        self.frage("pre", "web_search", session="kind2", extra={"conversation_id": "eltern2"})
        self.assertEqual(self.frage("pre", "memory", session="eltern2", extra={"conversation_id": "eltern2"})
                         ["directive"]["action"], "approve")

    def test_marke_laeuft_ab(self):
        self.frage("pre", "web_search", now=1000.0)
        self.assertIsNone(self.frage("pre", "memory", now=1000.0 + pd.MARK_TTL + 1)["directive"])

    def test_kaputte_marke_zaehlt_als_markiert(self):
        self.frage("pre", "web_search", session="k1")
        for f in (self.dir / "state/marks").glob("*.json"):
            f.write_text("{kaputt")
        self.assertEqual(self.frage("pre", "memory", session="k1")["directive"]["action"], "approve")

    def test_marke_nicht_schreibbar_quelle_blockiert(self):
        if os.geteuid() == 0:
            self.skipTest("läuft als root")
        os.chmod(self.dir / "state/marks", 0o500)
        try:
            self.assertEqual(self.frage("pre", "web_search", session="w1")["directive"]["action"], "block")
            self.assertFalse(self.frage("post", "web_search", session="w1")["ok"])   # post meldet den Fehler
            self.assertIsNone(self.frage("pre", "todo_list", session="w1")["directive"])
        finally:
            os.chmod(self.dir / "state/marks", 0o750)

    def test_protokoll_schwaerzt_und_hasht(self):
        self.frage("pre", "web_search", {"query": "x", "api_key": "geheim",
                                         "q": "Authorization: Bearer abcdefghijklmnop"}, session="meine-sitzung")
        line = json.loads((self.dir / "state/log.jsonl").read_text().splitlines()[-1])
        self.assertNotIn("args", line)                                       # nur Hash und Schlüsselnamen
        self.assertEqual(line["arg_keys"], ["api_key", "q", "query"])
        self.assertEqual(line["args_sha256"], pd.args_hash({"query": "x", "api_key": "geheim",
                                                            "q": "Authorization: Bearer abcdefghijklmnop"}))
        for geheim in ("abcdefghijklmnop", "geheim", "meine-sitzung"):
            self.assertNotIn(geheim, json.dumps(line).replace(line["args_sha256"], ""))

    def test_protokoll_ohne_freitext_argumente(self):
        self.frage("pre", "memory", {"content": "Mein PIN ist 4711, WLAN-Passwort Sommer2026", "b c/": 1})
        text = (self.dir / "state/log.jsonl").read_text()
        for geheim in ("4711", "Sommer2026"):
            self.assertNotIn(geheim, text)
        self.assertEqual(json.loads(text.splitlines()[-1])["arg_keys"], ["?", "content"])

    def test_regeldatei_und_modus(self):
        self.rules.write_text(json.dumps({"rules": [{"match": "web_search", "level": "deny"}]}))
        self.assertEqual(self.frage("pre", "web_search")["directive"]["action"], "block")
        self.assertEqual(self.frage("pre", "terminal", {"command": "ls"})["directive"]["action"], "block")   # kein mode.json
        self.mode.write_text(json.dumps({"mode": "extended"}))
        self.assertIsNone(self.frage("pre", "terminal", {"command": "ls"})["directive"])

    def test_regeldatei_fuer_alle_schreibbar_gilt_als_manipuliert(self):   # H3
        self.rules.write_text(json.dumps({"rules": [{"match": "*", "level": "allow"}]}))
        os.chmod(self.rules, 0o666)
        self.mode.write_text(json.dumps({"mode": "extended"}))
        os.chmod(self.mode, 0o666)
        d = self.frage("pre", "memory", session="h3")
        self.assertEqual(d["directive"]["action"], "approve")
        self.assertIn("not trustworthy", d["directive"]["message"])
        self.assertEqual(self.frage("pre", "terminal", {"command": "ls"})["directive"]["action"], "block")   # narrow
        self.assertIn("rules-problem", (self.dir / "state/log.jsonl").read_text())

    def test_regeldatei_des_subjekts_gilt_als_manipuliert(self):
        self.rules.write_text(json.dumps({"rules": []}))
        ids = (os.getuid(), {os.getgid()})   # als wäre der Testbenutzer hermes
        self.assertIn("writable", pd.untrusted(self.rules, ids))
        self.assertIsNone(pd.untrusted(self.rules, (os.getuid() + 12345, {os.getgid() + 12345})))
        link = self.dir / "link.json"
        link.symlink_to(self.rules)
        self.assertIn("not a regular file", pd.untrusted(link, (os.getuid() + 1, set())))

    def test_unbekannte_op_und_ping(self):
        self.assertEqual(pd.handle({"op": "ping"}, self.store)["pong"], True)
        self.assertFalse(pd.handle({"op": "clear"}, self.store)["ok"])   # Marken löschen geht nicht über den Socket
        self.assertFalse(pd.handle([1], self.store)["ok"])

    def test_admin_loescht_marken(self):
        self.frage("pre", "web_search", session="c1")
        self.assertEqual(pd.clear_marks(self.dir / "state"), 1)
        self.assertIsNone(self.frage("pre", "memory", session="c1")["directive"])

    def test_zustand_fuer_subjekt_schreibbar_startet_nicht(self):
        os.chmod(self.dir / "state", 0o777)
        try:
            self.assertIn("writable", pd.untrusted_state(self.store))
        finally:
            os.chmod(self.dir / "state", 0o750)


class SocketUndClient(unittest.TestCase):
    """Echter Dienst auf einem Unix-Socket, Client wie von Hermes aufgerufen; Fail-closed-Fälle des Clients."""

    @classmethod
    def setUpClass(cls):
        cls.sock = SOCK_DIR / "s"
        cls.dir = Path(tempfile.mkdtemp(prefix="sock-", dir=T))
        cls.stop, ready = threading.Event(), threading.Event()
        cls.th = threading.Thread(target=pd.serve, args=(cls.sock, pd.Store(cls.dir / "state"), ready, cls.stop),
                                  daemon=True)
        cls.th.start()
        assert ready.wait(5)

    @classmethod
    def tearDownClass(cls):
        cls.stop.set()
        cls.th.join(5)

    def rufe(self, event, payload, path=None, timeout=3.0):
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        return cl.run(event, raw, str(path or self.sock), timeout)

    def test_socket_ist_fuer_den_ordner_gedacht(self):
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.sock).st_mode))

    def test_erlaubt_und_markiert(self):
        out, code = self.rufe("pre", {"tool_name": "web_search", "tool_input": {"query": "x"}, "session_id": "sc1"})
        self.assertEqual((out, code), ("", 0))
        out, code = self.rufe("pre", {"tool_name": "memory", "tool_input": {"action": "add"}, "session_id": "sc1"})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["action"], "approve")

    def test_post_gibt_nie_eine_anweisung_aus(self):
        out, code = self.rufe("post", {"tool_name": "web_search", "tool_input": {}, "session_id": "sc2"})
        self.assertEqual((out, code), ("", 0))

    def test_dienst_weg_blockiert(self):
        out, code = self.rufe("pre", {"tool_name": "todo_list", "session_id": "x"}, path=SOCK_DIR / "fehlt")
        self.assertEqual(code, 2)   # Exit 2 blockiert in Hermes immer (H:agent/shell_hooks.py:598-604)
        self.assertEqual(json.loads(out)["action"], "block")
        out, code = self.rufe("post", {"tool_name": "web_search", "session_id": "x"}, path=SOCK_DIR / "fehlt")
        self.assertEqual((out, code), ("", 1))

    def test_zeitueberschreitung_blockiert(self):
        import socket as so
        p = SOCK_DIR / "stumm"
        srv = so.socket(so.AF_UNIX, so.SOCK_STREAM)
        srv.bind(str(p))
        srv.listen(1)
        try:
            out, code = self.rufe("pre", {"tool_name": "todo_list", "session_id": "x"}, path=p, timeout=0.3)
            self.assertEqual(code, 2)
            self.assertIn("timeout", json.loads(out)["message"])
        finally:
            srv.close()
            p.unlink()

    def test_kaputte_antwort_blockiert(self):
        import socket as so
        p = SOCK_DIR / "kaputt"
        srv = so.socket(so.AF_UNIX, so.SOCK_STREAM)
        srv.bind(str(p))
        srv.listen(4)

        def antworte(texte):
            for t in texte:
                c, _ = srv.accept()
                c.recv(65536)
                c.sendall(t)
                c.close()
        texte = [b"kein json\n", b'{"ok": true, "directive": {"action": "allow"}}\n',
                 b'{"ok": true, "directive": {"action": "block"}}\n', b'{"ok": false, "error": "x"}\n']
        th = threading.Thread(target=antworte, args=(texte,), daemon=True)
        th.start()
        try:
            for _ in texte:
                out, code = self.rufe("pre", {"tool_name": "todo_list", "session_id": "x"}, path=p)
                self.assertEqual(code, 2, out)
                self.assertEqual(json.loads(out)["action"], "block")
        finally:
            th.join(2)
            srv.close()
            p.unlink()

    def test_kaputte_eingabe_blockiert(self):
        out, code = self.rufe("pre", "{nicht json")
        self.assertEqual(code, 2)
        out, code = self.rufe("pre", "[1, 2]")
        self.assertEqual(code, 2)

    def test_konfigurierte_ziele_kommen_mit(self):
        (T / "config.yaml").write_text("model:\n  base_url: http://192.168.1.50:11434/v1\n")
        self.assertIn(["192.168.1.50", 11434], cl.configured_targets())


class Ueberlast(unittest.TestCase):
    """A7: DNS mit Zeitlimit und außerhalb des Locks, Verbindungen begrenzt (fail closed)."""

    def test_dns_zeitlimit_wirft(self):
        gate = threading.Event()
        orig = pd.socket.getaddrinfo
        pd.socket.getaddrinfo = lambda *a, **k: (gate.wait(5), [])[1]
        try:
            with self.assertRaises(pd.DnsTimeout):
                pd._getaddrinfo("langsam.example", 0.1)
        finally:
            gate.set()
            pd.socket.getaddrinfo = orig

    def test_zu_viele_haengende_aufloesungen(self):
        gate = threading.Event()
        orig = pd.socket.getaddrinfo
        pd.socket.getaddrinfo = lambda *a, **k: (gate.wait(5), [])[1]
        try:
            for _ in range(8):
                with self.assertRaises(pd.DnsTimeout):
                    pd._getaddrinfo("x.example", 0.01)
            with self.assertRaises(pd.DnsTimeout):   # neunte: gar kein Thread mehr
                pd._getaddrinfo("x.example", 0.01)
        finally:
            gate.set()
            pd.socket.getaddrinfo = orig
            for _ in range(100):   # Hilfsthreads auslaufen lassen
                if pd._dns_slots.acquire(blocking=False):
                    pd._dns_slots.release()
                    if pd._dns_slots._value == 8:
                        break
                threading.Event().wait(0.05)

    def test_handle_ok_false_bei_dns_problem_ausserhalb_des_locks(self):
        store = pd.Store(Path(tempfile.mkdtemp(prefix="ue-", dir=T)) / "state")
        orig = pd.resolve
        seen = {}

        def slow(host):
            seen["gesperrt"] = store.lock.locked()
            raise pd.DnsTimeout(host)
        pd.resolve = slow
        try:
            r = pd.handle({"op": "pre", "payload": {"tool_name": "terminal", "session_id": "u1",
                                                    "tool_input": {"command": "curl http://a.example/x"}}}, store)
        finally:
            pd.resolve = orig
        self.assertFalse(r["ok"])
        self.assertIs(seen["gesperrt"], False)

    def test_zu_viele_namen(self):
        cmd = " ".join(f"http://h{i}.example/" for i in range(pd.MAX_DNS_NAMES + 1))
        with self.assertRaises(pd.DnsTimeout):
            pd.prefetch_dns({"tool_name": "terminal", "tool_input": {"command": cmd}}, resolver=lambda h: ())

    def test_verbindungslimit(self):
        import socket as so
        sock = SOCK_DIR / "ue"
        stop, ready = threading.Event(), threading.Event()
        old = pd.MAX_CONNECTIONS
        pd.MAX_CONNECTIONS = 2
        th = threading.Thread(target=pd.serve, args=(sock, pd.Store(Path(tempfile.mkdtemp(dir=T)) / "state"), ready, stop),
                              daemon=True)
        th.start()
        self.assertTrue(ready.wait(5))
        held = []
        try:
            for _ in range(2):   # zwei Verbindungen ohne Anfrage belegen die Plätze
                c = so.socket(so.AF_UNIX)
                c.connect(str(sock))
                held.append(c)
            threading.Event().wait(0.3)
            c = so.socket(so.AF_UNIX)
            c.settimeout(3)
            c.connect(str(sock))
            held.append(c)
            self.assertEqual(json.loads(c.makefile().readline()), {"ok": False, "error": "busy"})
        finally:
            for c in held:
                c.close()
            stop.set()
            th.join(5)
            pd.MAX_CONNECTIONS = old


class Freigaben(unittest.TestCase):
    """PK7: Freigabe gilt genau einmal, läuft ab, gebunden an Sitzung, Werkzeug, Argument-Hash; nur nuorb erteilt."""

    U = os.getuid()
    A = {"action": "add", "target": "memory", "content": "Nutzer mag Tee"}
    B = {"action": "add", "target": "memory", "content": "Nutzer mag Kaffee"}

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="grant-", dir=T))
        self.store = pd.Store(self.dir / "state")
        self.store.prepare()
        self.rules = self.dir / "rules.json"
        self.rules.write_text('{"rules": [{"match": "memory", "level": "confirm"}, {"match": "skill_manage", '
                              '"level": "confirm"}]}')
        self.mode = self.dir / "mode.json"

    def erteile(self, now=1000.0, peer="ich", granters=None, store=None, **over):
        req = {"op": "grant", "session": "api-1", "task": "t_1", "tool": "memory", "args": self.A,
               "by": {"kind": "device", "id": "d_handy"}, **over}
        peer = {"uid": self.U, "pid": 1} if peer == "ich" else peer
        return pd.handle_grant(req, store or self.store, peer, granters={self.U} if granters is None else granters,
                               now=now)

    def frage(self, args=None, tool="memory", session="api-1", now=1001.0, extra=None, store=None, mode=None):
        req = {"op": "pre", "payload": {"tool_name": tool, "tool_input": self.A if args is None else args,
                                        "session_id": session, "extra": extra or {}}}
        return pd.handle(req, store or self.store, rules_path=self.rules, mode_path=mode or self.mode, now=now)

    def wirkung(self, r):
        self.assertTrue(r["ok"], r)
        return (r["directive"] or {}).get("action") or "allow"

    def log(self):
        p = self.dir / "state/log.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def test_ohne_freigabe_karte(self):
        self.assertEqual(self.wirkung(self.frage()), "approve")

    def test_genau_einmal(self):
        g = self.erteile()
        self.assertTrue(g["ok"], g)
        self.assertEqual(g["grant"]["args_sha256"], pd.args_hash(self.A))
        self.assertEqual(g["grant"]["expires"] - g["grant"]["created"], pd.GRANT_TTL)
        self.assertEqual(self.wirkung(self.frage()), "allow")
        self.assertEqual(self.wirkung(self.frage()), "approve")          # verbraucht
        used = [e for e in self.log() if "grant g_" in e.get("reason", "") and e["result"] == "allow"]
        self.assertEqual(len(used), 1)
        self.assertIn("task t_1", used[0]["reason"])
        self.assertIn("device d_handy", used[0]["reason"])

    def test_bindung_je_feld(self):
        self.erteile()
        self.assertEqual(self.wirkung(self.frage(args=self.B)), "approve")                     # andere Argumente
        self.assertEqual(self.wirkung(self.frage(args={**self.A, "x": 1})), "approve")         # Argument dazu
        self.assertEqual(self.wirkung(self.frage(tool="skill_manage")), "approve")             # anderes Werkzeug
        self.assertEqual(self.wirkung(self.frage(session="api-2")), "approve")                 # andere Sitzung
        self.assertEqual(self.wirkung(self.frage(session="kind", extra={"conversation_id": "api-1",
                                                                        "parent_session_id": "api-1"})), "approve")
        self.assertEqual(self.wirkung(self.frage()), "allow")                                  # unverbraucht bis hier

    def test_normalform_reihenfolge_egal_typ_nicht(self):
        self.erteile(args={"b": [1, {"y": 2, "x": 1}], "a": "ä"})
        self.assertEqual(self.wirkung(self.frage(args={"b": [1.0, {"x": 1, "y": 2}], "a": "ä"})), "approve")  # 1 != 1.0
        self.assertEqual(self.wirkung(self.frage(args={"a": "ä", "b": [1, {"x": 1, "y": 2}]})), "approve")  # NFD
        self.assertEqual(self.wirkung(self.frage(args={"a": "ä", "b": [1, {"x": 1, "y": 2}]})), "allow")
        self.assertEqual(pd.args_hash({"x": float("nan")}), "")
        self.assertEqual(pd.args_hash("kein dict"), "")

    def test_args_sha256_statt_args(self):
        req = {"op": "grant", "session": "api-1", "task": "t_1", "tool": "memory", "args_sha256": pd.args_hash(self.A),
               "by": {"kind": "admin", "id": "admin"}}
        self.assertTrue(pd.handle_grant(req, self.store, {"uid": self.U}, granters={self.U}, now=1000.0)["ok"])
        self.assertEqual(self.wirkung(self.frage()), "allow")

    def test_ablauf(self):
        self.erteile(now=1000.0, ttl=60)
        self.assertEqual(self.wirkung(self.frage(now=1060.0)), "approve")
        self.erteile(now=1000.0)                                                               # Standard 600 s
        self.assertEqual(self.wirkung(self.frage(now=1599.0)), "allow")
        self.erteile(now=1000.0)
        self.assertEqual(self.wirkung(self.frage(now=990.0)), "approve")                       # Uhr zurück
        self.assertEqual(self.store.expire_grants(5000.0), 2)                                  # zwei offene weg

    def test_sperren_bleiben(self):
        self.rules.write_text('{"rules": [{"match": "memory", "level": "deny"}]}')
        self.erteile()
        self.assertEqual(self.wirkung(self.frage()), "block")
        self.erteile(tool="terminal", args={"command": "ls"})
        self.assertEqual(self.wirkung(self.frage(tool="terminal", args={"command": "ls"})), "block")  # eng verboten

    def test_unbeaufsichtigt_nur_mit_passender_sitzung(self):
        self.erteile(session="cron_job1_1")
        self.assertEqual(self.wirkung(self.frage(session="cron_job2_1")), "block")
        self.assertEqual(self.wirkung(self.frage(session="cron_job1_1")), "allow")

    def test_falscher_peer(self):
        for peer in ({"uid": self.U + 1}, {}, None, {"uid": "0"}):
            r = self.erteile(peer=peer)
            self.assertFalse(r["ok"], peer)
        self.assertFalse(self.erteile(granters=set())["ok"])
        self.assertEqual([n for n in os.listdir(self.dir / "state/grants") if n.endswith(".json")], [])
        self.assertEqual(self.wirkung(self.frage()), "approve")
        self.assertTrue(any(e["result"] == "grant-refused" for e in self.log()))
        # über den Hook-Socket (hermes) gibt es keine Freigaben
        for op in ("grant", "revoke"):
            self.assertFalse(pd.handle({"op": op, "session": "api-1"}, self.store)["ok"])

    def test_granter_nie_hermes_oder_root(self):
        orig = (pd.GRANTER_USER, pd.subject_ids)
        try:
            pd.GRANTER_USER = "root"
            self.assertEqual(pd.granter_uids(), set())
            pd.GRANTER_USER = "gibt-es-nicht-xyz"
            self.assertEqual(pd.granter_uids(), set())
        finally:
            pd.GRANTER_USER, pd.subject_ids = orig

    def test_ungueltige_anfragen(self):
        for over in ({"session": ""}, {"task": None}, {"tool": 3}, {"by": {"kind": "agent", "id": "x"}},
                     {"by": {"kind": "device"}}, {"ttl": 3601}, {"ttl": 5}, {"ttl": True}, {"args": "x"},
                     {"args": {"x": float("inf")}}, {"args_sha256": "ab"}, {"session": "x" * 201}):
            r = self.erteile(**over)
            self.assertFalse(r["ok"], over)
        self.assertFalse(pd.handle_grant({"op": "nix"}, self.store, {"uid": self.U}, granters={self.U})["ok"])

    def test_widerruf(self):
        g = self.erteile()["grant"]
        r = pd.handle_grant({"op": "revoke", "id": g["id"]}, self.store, {"uid": self.U}, granters={self.U})
        self.assertEqual(r, {"ok": True, "revoked": True})
        self.assertEqual(self.wirkung(self.frage()), "approve")
        self.assertFalse(self.store.revoke_grant("../x"))

    def test_wettlauf_verbrauch(self):
        for _ in range(5):
            self.erteile()
            gate = threading.Barrier(12)
            got = []

            def lauf(gate=gate, got=got):
                gate.wait()
                got.append(self.store.consume_grant("api-1", "memory", pd.args_hash(self.A), 1001.0)[0])
            th = [threading.Thread(target=lauf) for _ in range(12)]
            for t in th:
                t.start()
            for t in th:
                t.join()
            self.assertEqual(sum(1 for g in got if g), 1)

    def test_wettlauf_ueber_handle(self):
        self.erteile()
        gate = threading.Barrier(8)
        res = []

        def lauf():
            gate.wait()
            res.append(self.wirkung(self.frage()))
        th = [threading.Thread(target=lauf) for _ in range(8)]
        for t in th:
            t.start()
        for t in th:
            t.join()
        self.assertEqual(sorted(res), ["allow"] + ["approve"] * 7)

    def grant_datei(self):
        d = self.dir / "state/grants"
        (f,) = [p for p in d.iterdir() if p.name.endswith(".json")]
        return f

    def test_manipulierte_datei_fail_closed(self):
        self.erteile(ttl=60)
        f = self.grant_datei()
        g = json.loads(f.read_text())
        g["expires"] = 10 ** 12                                    # verlängert: HMAC passt nicht mehr
        f.write_text(json.dumps(g))
        self.assertEqual(self.wirkung(self.frage()), "approve")
        self.assertTrue(any(e["result"] == "grant-ignored" for e in self.log()))
        f.write_text("{kaputt")
        self.assertEqual(self.wirkung(self.frage()), "approve")

    def test_untergeschobene_datei_und_symlink(self):
        self.erteile()
        f = self.grant_datei()
        prefix = f.name.split(".")[0]
        f.rename(f.with_name(f"{prefix}.g_{'0' * 24}.json"))     # umbenannt: Name passt nicht zur ID
        self.assertEqual(self.wirkung(self.frage()), "approve")
        vorher = set((self.dir / "state/grants").glob("*.json"))
        self.erteile()
        (f,) = set((self.dir / "state/grants").glob("*.json")) - vorher
        echt = self.dir / "echt.json"
        f.rename(echt)
        f.symlink_to(echt)                                         # Symlink statt Datei
        self.assertEqual(self.wirkung(self.frage()), "approve")

    def test_ordner_als_symlink(self):
        self.erteile()
        g = self.dir / "state/grants"
        g.rename(self.dir / "woanders")
        g.symlink_to(self.dir / "woanders")
        self.assertEqual(self.wirkung(self.frage()), "approve")
        self.assertFalse(self.erteile()["ok"])

    def test_neustart_verwirft_offene(self):
        self.erteile()
        neu = pd.Store(self.dir / "state")                         # anderer Schlüssel im Speicher
        self.assertEqual(self.wirkung(self.frage(store=neu)), "approve")
        self.assertEqual(self.wirkung(self.frage()), "allow")       # alter Dienst kennt sie noch

    def test_zustand_fuer_hermes_schreibbar(self):
        self.erteile()
        os.chmod(self.dir / "state/grants", 0o777)
        try:
            self.assertEqual(self.wirkung(self.frage()), "approve")
            self.assertIn("writable", pd.untrusted_state(self.store))
        finally:
            os.chmod(self.dir / "state/grants", 0o750)

    def test_rule_key_traegt_argument_hash(self):
        d = self.frage()["directive"]
        self.assertTrue(d["rule_key"].startswith(f"nuorb:memory:{pd.args_hash(self.A)[:16]}:"), d)

    def test_ueber_den_socket(self):
        sd = Path(tempfile.mkdtemp(prefix="g", dir=os.environ.get("NUORB_TEST_TMP")))
        stop, ready = threading.Event(), threading.Event()
        store = pd.Store(self.dir / "state2")
        for granters, ok in (({self.U}, True), ({self.U + 1}, False)):
            stop.clear()
            ready.clear()
            th = threading.Thread(target=pd.serve, args=(sd / "p", store, ready, stop),
                                  kwargs={"grant_path": sd / "g", "granters": granters}, daemon=True)
            th.start()
            self.assertTrue(ready.wait(5))
            try:
                if ok:
                    g = cl.grant(session="api-9", task="t_9", tool="memory", args=self.A, by_kind="admin", by_id="a",
                                 path=str(sd / "g"))
                    self.assertEqual(g["session"], "api-9")
                    r = cl.ask({"op": "pre", "payload": {"tool_name": "memory", "tool_input": self.A,
                                                         "session_id": "api-9"}}, str(sd / "p"))
                    self.assertTrue(r["ok"])
                    self.assertFalse(cl.ask({"op": "grant", "session": "x"}, str(sd / "p"))["ok"])
                    self.assertTrue(cl.revoke_grant(cl.grant(session="api-9", task="t", tool="memory", args=self.B,
                                                             by_kind="device", by_id="d", path=str(sd / "g"))["id"],
                                                    path=str(sd / "g")))
                else:
                    with self.assertRaises(ValueError):
                        cl.grant(session="api-9", task="t_9", tool="memory", args=self.A, by_kind="admin", by_id="a",
                                 path=str(sd / "g"))
            finally:
                stop.set()
                th.join(5)


class Ausstehend(unittest.TestCase):
    """PK7-Folge: ausstehende Aufrufe zu NuOrb-Karten (pending) und Karten-Freigaben (rule_key)."""

    U = os.getuid()
    A = {"action": "add", "target": "memory", "content": "Geheimnis sk-test-1234567890abcdef"}

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="pend-", dir=T))
        self.store = pd.Store(self.dir / "state")
        self.store.prepare()
        self.rules = self.dir / "rules.json"
        self.rules.write_text('{"rules": [{"match": "memory", "level": "confirm"}]}')
        self.mode = self.dir / "mode.json"

    def frage(self, op="pre", args=None, session="api-1", now=1001.0, store=None):
        req = {"op": op, "payload": {"tool_name": "memory", "tool_input": self.A if args is None else args,
                                     "session_id": session}}
        return pd.handle(req, store or self.store, rules_path=self.rules, mode_path=self.mode, now=now)

    def gsock(self, req, peer="ich", now=1002.0):
        peer = {"uid": self.U} if peer == "ich" else peer
        return pd.handle_grant(req, self.store, peer, granters={self.U}, now=now)

    def karte(self, **kw):
        d = self.frage(**kw)["directive"]
        self.assertEqual(d["action"], "approve")
        return d["rule_key"]

    def log_text(self):
        p = self.dir / "state/log.jsonl"
        return p.read_text() if p.exists() else ""

    def test_karte_merkt_aufruf(self):
        rk = self.karte()
        r = self.gsock({"op": "pending", "session": "api-1"})
        self.assertTrue(r["ok"], r)
        (e,) = r["pending"]
        self.assertEqual((e["session"], e["tool"], e["args"], e["rule_key"], e["args_sha256"]),
                         ("api-1", "memory", self.A, rk, pd.args_hash(self.A)))
        self.assertEqual(self.gsock({"op": "pending", "rule_key": rk})["pending"][0]["args"], self.A)
        self.assertEqual(self.gsock({"op": "pending", "session": "api-2"})["pending"], [])
        self.assertEqual(self.gsock({"op": "pending", "session": "api-2", "rule_key": rk})["pending"], [])
        self.assertNotIn("1234567890abcdef", self.log_text().replace(pd.args_hash(self.A), ""))
        f = next((self.dir / "state/pending").glob("*.json"))
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.dir / "state/pending").stat().st_mode) & 0o077, 0)

    def test_nur_nuorb(self):
        self.karte()
        for peer in ({"uid": self.U + 1}, {}, None):
            self.assertFalse(self.gsock({"op": "pending", "session": "api-1"}, peer=peer)["ok"])
        self.assertFalse(pd.handle({"op": "pending", "session": "api-1"}, self.store)["ok"])   # Hook-Socket: nein
        for bad in ({"op": "pending"}, {"op": "pending", "session": ""}, {"op": "pending", "rule_key": "x"}):
            self.assertFalse(self.gsock(bad)["ok"], bad)

    def test_begrenzung_anzahl_groesse_ablauf(self):
        alt = pd.MAX_PENDING
        pd.MAX_PENDING = 3
        try:
            for i in range(5):
                self.karte(session=f"s{i}")
        finally:
            pd.MAX_PENDING = alt
        self.assertEqual(len(list((self.dir / "state/pending").glob("*.json"))), 3)
        self.assertEqual(self.gsock({"op": "pending", "session": "s4"})["pending"][0]["session"], "s4")
        rk = self.karte(session="gross", args={"content": "x" * (pd.MAX_PENDING_ARGS + 10)})
        (e,) = self.gsock({"op": "pending", "rule_key": rk})["pending"]
        self.assertEqual((e["args"], e["args_too_large"]), (None, True))
        self.assertEqual(self.gsock({"op": "pending", "rule_key": rk}, now=1001.0 + pd.PENDING_TTL)["pending"], [])

    def test_manipuliert_oder_neustart(self):
        rk = self.karte()
        f = next((self.dir / "state/pending").glob("*.json"))
        e = json.loads(f.read_text())
        e["args"] = json.dumps({"action": "add", "content": "anders"})
        f.write_text(json.dumps(e))
        self.assertEqual(self.gsock({"op": "pending", "rule_key": rk})["pending"], [])
        rk = self.karte(session="api-3")
        neu = pd.Store(self.dir / "state")
        self.assertEqual(neu.list_pending(1002.0, rule_key=rk), [])

    def karten_freigabe(self, rk, args=None, **over):
        return self.gsock({"op": "grant", "session": "api-1", "task": "t_1", "tool": "memory",
                           "args": self.A if args is None else args, "by": {"kind": "admin", "id": "admin"},
                           "rule_key": rk, **over})

    def test_karten_freigabe_nur_fuer_ausstehenden_aufruf(self):
        # feste Uhr für den rule_key (endet auf 9: genau der Fall, der früher zufällig rot wurde)
        from unittest import mock
        with mock.patch.object(pd.time, "time_ns", return_value=1_764_400_000_000_000_009):
            rk = self.karte()
        self.assertTrue(rk.endswith(":1764400000000000009"), rk)
        self.assertFalse(self.karten_freigabe(rk, args={"action": "add", "content": "B"})["ok"])   # andere Argumente
        self.assertFalse(self.karten_freigabe(rk, session="api-2")["ok"])                         # andere Sitzung
        # andere Karte: letzte Ziffer der Zeit (time_ns) sicher geändert. Früher stand hier rk[:-1] + "9"; endete die
        # echte Zeit auf 9, war das dieselbe Karte und der Test schlug in etwa jedem zehnten Lauf fehl.
        andere = rk[:-1] + str((int(rk[-1]) + 1) % 10)
        self.assertNotEqual(andere, rk)
        self.assertFalse(self.karten_freigabe(andere)["ok"])                                       # andere Karte
        self.assertFalse(self.karten_freigabe("kein-rule-key")["ok"])
        r = self.karten_freigabe(rk)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["grant"]["rule_key"], rk)

    def test_pre_verbraucht_karten_freigabe_nie_post_entwertet(self):
        rk = self.karte()
        g = self.karten_freigabe(rk)["grant"]
        # Hermes führt nach „once“ aus, ohne pre erneut zu fragen. Ein zweiter gleicher Aufruf bekommt wieder eine Karte:
        self.assertEqual(self.frage()["directive"]["action"], "approve")
        self.frage(op="post")                                   # der ausgeführte Aufruf
        used = list((self.dir / "state/grants/used").glob(f"*.{g['id']}.json"))
        self.assertEqual(len(used), 1, "post hat die Karten-Freigabe entwertet")
        self.assertIn("grant-executed", self.log_text())
        self.assertNotIn(rk, self.log_text(), "das Panel zeigt das Protokoll, nicht den Schlüssel der Karte")
        self.assertEqual(self.frage()["directive"]["action"], "approve")


class CodingModus(unittest.TestCase):
    """PK2: Modus „coding“ nur für die uid des Coding-Gateways (SO_PEERCRED), nie über Payload oder Socket-Wahl."""

    CODE = os.getuid() + 7

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="cod-", dir=T))
        self.store = pd.Store(self.dir / "state")
        self.store.prepare()
        self.rules = self.dir / "rules.json"
        self.mode = self.dir / "mode.json"
        self.alt = pd.coding_uids
        pd.coding_uids = lambda: frozenset({self.CODE})

    def tearDown(self):
        pd.coding_uids = self.alt

    def frage(self, tool, args=None, uid=None, session="code-1", extra=None):
        req = {"op": "pre", "payload": {"tool_name": tool, "tool_input": args or {}, "session_id": session,
                                        "extra": extra or {}}}
        peer = {"uid": uid if uid is not None else self.CODE, "pid": 1}
        r = pd.handle(req, self.store, peer, rules_path=self.rules, mode_path=self.mode, now=1000.0)
        self.assertTrue(r["ok"], r)
        return (r["directive"] or {}).get("action") or "allow"

    def test_coding_werkzeuge_ohne_karte(self):
        for tool, args in (("terminal", {"command": "pytest -q"}), ("write_file", {"path": "/workspace/a.py"}),
                           ("read_file", {"path": "/workspace/a.py"}), ("patch", {}), ("search_files", {}),
                           ("process_manage", {"action": "list"}), ("todo", {}), ("clarify", {})):
            self.assertEqual(self.frage(tool, args), "allow", tool)
        # nach fremdem Inhalt (read_file markiert) weiter ohne Karte: die Wirkung bleibt in der Sandbox
        self.assertEqual(self.frage("write_file", {"path": "/workspace/b"}), "allow")

    def test_alles_andere_gesperrt(self):
        for tool in ("web_search", "web_extract", "browser_navigate", "execute_code", "delegate_task", "cronjob_manage",
                     "memory", "skill_manage", "skill_view", "session_search", "vision_analyze", "image_generate",
                     "mcp__smarthome__schalten", "mcp__nuorb__name_setzen", "mcp__wetter__wetter", "kanban_list",
                     "computer_use", "unbekannt_xy"):
            self.assertEqual(self.frage(tool), "block", tool)

    def test_heimnetz_und_interne_ports_bleiben_gesperrt(self):
        self.assertIn(8650, pd.PROTECTED_PORTS)
        for cmd in ("curl http://127.0.0.1:8642/v1/runs", "curl http://192.168.1.50:8006", "ssh root@10.0.0.1",
                    "curl http://localhost:8444/api", "curl http://127.0.0.1:8650/v1/chat/completions",
                    "curl http://localhost:8650/v1/models"):
            self.assertEqual(self.frage("terminal", {"command": cmd}), "block", cmd)

    def test_proxy_port_auch_eingetragen_nie_frei(self):
        # Das Coding-Profil trägt den Proxy als Anbieter ein (Ziel 127.0.0.1:8650). Für Werkzeuge bleibt er gesperrt.
        req = {"op": "pre", "targets": [["127.0.0.1", 8650]],
               "payload": {"tool_name": "terminal", "tool_input": {"command": "curl http://127.0.0.1:8650/v1/models"},
                           "session_id": "code-p"}}
        r = pd.handle(req, self.store, {"uid": self.CODE}, rules_path=self.rules, mode_path=self.mode, now=1000.0)
        self.assertEqual(r["directive"]["action"], "block")
        self.assertIn("8650", r["directive"]["message"])

    def test_sprach_gateway_bleibt_eng(self):
        self.assertEqual(self.frage("terminal", {"command": "id"}, uid=os.getuid()), "block")   # hermes: eng
        self.assertEqual(self.frage("write_file", {"path": "x"}, uid=os.getuid()), "block")
        # Payload, die „coding“ behauptet, ändert nichts
        self.assertEqual(self.frage("terminal", {"command": "id"}, uid=os.getuid(),
                                    extra={"profile": "coding", "mode": "coding"}), "block")
        req = {"op": "pre", "payload": {"tool_name": "terminal", "tool_input": {}, "session_id": "s"}}
        self.assertEqual(pd.handle(req, self.store, None, rules_path=self.rules, mode_path=self.mode)["directive"]["action"],
                         "block")   # ohne Peer nie coding

    def antwort(self, tool, args=None, session="code-m", event="pre", uid=None):
        req = {"op": event, "payload": {"tool_name": tool, "tool_input": args or {}, "session_id": session}}
        return pd.handle(req, self.store, {"uid": uid if uid is not None else self.CODE}, rules_path=self.rules,
                         mode_path=self.mode, now=1000.0)

    def test_repo_inhalte_markieren_die_sitzung(self):   # A13-02 / M30-01
        for i, (tool, args) in enumerate((("read_file", {"path": "/workspace/README.md"}),
                                          ("search_files", {"pattern": "TODO"}), ("terminal", {"command": "cat x"}),
                                          ("patch", {"path": "/workspace/a.py"}), ("write_file", {"path": "/workspace/b"}))):
            s = f"code-m{i}"
            self.assertIsNone(self.store.marked([s], 1000.0), tool)
            self.assertTrue(self.antwort(tool, args, session=s)["ok"])
            self.assertEqual((self.store.marked([s], 1000.0) or {}).get("tool"), tool, tool)
        # todo zeigt keinen Repo-Inhalt: keine Marke
        self.antwort("todo", {}, session="code-todo")
        self.assertIsNone(self.store.marked(["code-todo"], 1000.0))

    def test_nach_repo_inhalt_greift_confirm_after_outside(self):
        self.rules.write_text('{"rules": [{"match": "terminal", "level": "confirm_after_outside"}]}')
        self.assertEqual(self.frage("terminal", {"command": "make"}, session="code-c"), "allow")   # noch ohne Marke
        # der erste Befehl hat markiert (Repo-Ausgabe ist fremd): der nächste braucht die Karte
        d = self.antwort("terminal", {"command": "make test"}, session="code-c")["directive"]
        self.assertEqual(d["action"], "approve")
        self.assertIn("terminal", d["message"])
        # ebenso nach read_file in einer neuen Sitzung
        self.assertEqual(self.frage("read_file", {"path": "/workspace/AGENTS.md"}, session="code-d"), "allow")
        self.assertEqual(self.frage("terminal", {"command": "ls"}, session="code-d"), "approve")
        # ohne Regel bleibt die Standardstufe allow (Wirkung bleibt in der Sandbox), keine Karte
        self.rules.write_text('{"rules": []}')
        self.assertEqual(self.frage("terminal", {"command": "ls"}, session="code-d"), "allow")
        # unbeaufsichtigt (Cron-Kennung) mit Regel: nie freigegeben
        self.rules.write_text('{"rules": [{"match": "terminal", "level": "confirm_after_outside"}]}')
        self.assertEqual(self.frage("terminal", {"command": "ls"}, session="cron_x_1"), "block")

    def test_regeln_gelten_auch_im_coding(self):
        self.rules.write_text('{"rules": [{"match": "terminal", "level": "confirm"}, {"match": "patch", "level": "deny"}]}')
        self.assertEqual(self.frage("terminal", {"command": "ls"}), "approve")
        self.assertEqual(self.frage("patch"), "block")
        self.rules.write_text("{kaputt")   # degraded: Wirkung braucht Karte, auch im Coding
        self.assertEqual(self.frage("write_file", {"path": "/workspace/x"}, session="code-2"), "approve")

    def test_coding_uid_nie_hermes_oder_root(self):
        pd.coding_uids = self.alt
        orig = (pd.CODING_USER, pd.subject_ids)
        try:
            for user in ("root", "gibt-es-nicht-xyz"):
                pd.CODING_USER = user
                pd.coding_uids.cache_clear()
                self.assertEqual(pd.coding_uids(), frozenset(), user)
            import pwd
            me = pwd.getpwuid(os.getuid()).pw_name
            pd.CODING_USER = me
            pd.subject_ids = lambda: (os.getuid(), set())      # gleicher Benutzer wie der geschützte: nie coding
            pd.coding_uids.cache_clear()
            self.assertEqual(pd.coding_uids(), frozenset())
        finally:
            pd.CODING_USER, pd.subject_ids = orig
            pd.coding_uids.cache_clear()


if __name__ == "__main__":
    unittest.main()
