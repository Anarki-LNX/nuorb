"""Unit-Tests für die Werkzeug-Regeln (S5/S6, ab v0.7.8 mit Policy-Dienst): Client nuorb_policy.py und die Hilfen in
nuorb_common (Werkzeuglisten aller Plattformen, agent.disabled_toolsets, Freigaben, Hooks, Regeldatei).
Die Entscheidungen selbst prüft test_policyd.py."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from _lade import APP, lade, temp_ordner

T = temp_ordner("policy")
ENV = {"HERMES_HOME": str(T), "NUORB_MODELS": str(T / "models"), "NUORB_POLICY_RULES": str(T / "pol/rules.json"),
       "NUORB_POLICY_STATE": str(T / "pol/state")}
pol = lade("nuorb_policy_test", APP / "nuorb_policy.py", ENV)
jc = lade("nuorb_common_policy_test", APP / "nuorb_common.py", ENV)


class AdminSchnittstelle(unittest.TestCase):
    """admin_main.py importiert nuorb_policy für Prüfung und Anzeige von rules.json: das bleibt."""

    def test_parse_und_load_rules(self):
        _, err = pol.parse_rules({"rules": [{"match": "x", "level": "allow", "timeout": 0}]})
        self.assertEqual(len(err), 1)
        p = T / "admin-rules.json"
        p.write_text(json.dumps({"rules": [{"match": "x", "level": "deny"}, {"match": "y", "level": "nein"}]}))
        rules, problem = pol.load_rules(p)
        self.assertEqual([r["match"] for r in rules], ["x"])   # ungültige werden angezeigt, nicht als Regel
        self.assertIn("invalid rules act as deny", problem)
        self.assertEqual(pol.load_rules(T / "fehlt.json"), ([], None))

    def test_template_ist_gueltig(self):
        rules, err = pol.parse_rules(jc.POLICY_TEMPLATE)
        self.assertEqual((rules, err), ([], []))


class Konfiguration(unittest.TestCase):
    def test_enger_standard_und_hooks(self):
        data: dict = {"hooks": {"pre_tool_call": [{"command": "/eigener/hook.sh"}]}}
        self.assertTrue(jc.apply_tools_policy(data, "narrow"))
        self.assertEqual(data["platform_toolsets"]["api_server"], jc.TOOLSETS["narrow"])
        self.assertNotIn("terminal", data["platform_toolsets"]["api_server"])
        pre_h = data["hooks"]["pre_tool_call"]
        self.assertTrue(pre_h[0]["command"].endswith("nuorb_policy.py pre") and pre_h[0]["fail_closed"] is True)
        self.assertEqual(pre_h[0]["matcher"], ".*")
        self.assertEqual(len(pre_h), 1)   # A1 Runde 2: im engen Modus nur NuOrbs Hooks (Erlaubnisliste)
        self.assertEqual(data["nuorb_removed"]["hooks.pre_tool_call[0]"], {"command": "/eigener/hook.sh"})   # nicht weg
        post_h = data["hooks"]["post_tool_call"][0]
        self.assertTrue(post_h["command"].endswith("nuorb_policy.py post"))
        self.assertEqual(post_h["matcher"], ".*")   # M2: session_search & Co. laufen auch durch post
        self.assertFalse(jc.apply_tools_policy(data, "narrow"))   # zweiter Lauf ändert nichts

    def test_jede_plattform_ausdruecklich(self):   # H1: Default-deny
        data: dict = {"platform_toolsets": {"telegram": ["hermes-telegram"], "meinplugin": ["hermes-meinplugin"]}}
        jc.apply_tools_policy(data, "narrow")
        pt = data["platform_toolsets"]
        for plat in jc.KNOWN_PLATFORMS:
            self.assertIn(plat, pt)
        self.assertEqual(pt["cron"], ["web", "vision", "skills", "todo", "memory", "session_search"])
        self.assertEqual(pt["telegram"], [])
        self.assertEqual(pt["webhook"], [])
        self.assertEqual(pt["meinplugin"], [])   # unbekannte Plattform: nichts
        self.assertEqual(pt["cli"], jc.TOOLSETS["narrow"])

    def test_globale_sperre_im_engen_modus(self):   # H1: gilt auch für Cron-Jobs mit enabled_toolsets
        data: dict = {"agent": {"disabled_toolsets": ["meins"]}}
        jc.apply_tools_policy(data, "narrow")
        dis = data["agent"]["disabled_toolsets"]
        for ts in ("terminal", "file", "code_execution", "browser", "delegation"):
            self.assertIn(ts, dis)
        self.assertIn("meins", dis)   # eigener Eintrag bleibt
        jc.apply_tools_policy(data, "extended")
        dis = data["agent"]["disabled_toolsets"]
        self.assertNotIn("terminal", dis)
        self.assertIn("computer_use", dis)
        self.assertIn("meins", dis)

    def test_erweitert(self):
        data: dict = {}
        jc.apply_tools_policy(data, "extended")
        self.assertEqual(data["platform_toolsets"]["api_server"], ["hermes-api-server"])
        self.assertEqual(data["platform_toolsets"]["cron"], ["hermes-api-server"])   # nie mehr als der API-Server
        self.assertEqual(data["platform_toolsets"]["telegram"], [])
        self.assertEqual(len(data["hooks"]["pre_tool_call"]), 1)   # Regeln gelten auch erweitert

    def test_freigaben_unbeaufsichtigt_immer_ablehnen(self):
        data: dict = {"approvals": {"mode": "off", "cron_mode": "approve"}, "cron": {"allow_agent_scheduling": True}}
        jc.apply_tools_policy(data, "extended")
        self.assertEqual(data["approvals"]["mode"], "manual")
        for k in ("cron_mode", "unattended_mode", "single_query_mode"):
            self.assertEqual(data["approvals"][k], "deny")
        self.assertFalse(data["cron"]["allow_agent_scheduling"])

    def test_modus_fuer_den_dienst(self):
        jc.POLICY_DIR.mkdir(parents=True, exist_ok=True)
        jc.apply_tools_policy({}, "extended")
        self.assertEqual(json.loads(jc.POLICY_MODE.read_text())["mode"], "extended")
        jc.apply_tools_policy({}, "narrow")
        self.assertEqual(json.loads(jc.POLICY_MODE.read_text())["mode"], "narrow")
        self.assertEqual(jc.POLICY_MODE.stat().st_mode & 0o777, 0o644)

    def test_allowlist_nur_fuer_die_eigenen_hooks(self):
        jc.allow_policy_hooks(T)
        jc.allow_policy_hooks(T)
        d = json.loads((T / "shell-hooks-allowlist.json").read_text())
        self.assertEqual(sorted(e["event"] for e in d["approvals"]), ["post_tool_call", "pre_tool_call"])

    def test_zustand_ohne_datei_ist_eng(self):
        self.assertEqual(jc.tools_state()["mode"], "narrow")


class Regeldatei(unittest.TestCase):
    def setUp(self):
        jc.POLICY_RULES.unlink(missing_ok=True)
        jc.POLICY_LEGACY_RULES.unlink(missing_ok=True)

    def test_neu_angelegt_leer_und_nicht_fuer_alle_schreibbar(self):
        self.assertTrue(jc.ensure_policy_rules())
        self.assertFalse(jc.ensure_policy_rules())
        self.assertEqual(json.loads(jc.POLICY_RULES.read_text())["rules"], [])
        self.assertEqual(jc.POLICY_RULES.stat().st_mode & 0o022, 0)

    def test_alte_regeln_nur_verschaerfend_uebernommen(self):   # H3: die alte Datei konnte hermes schreiben
        jc.POLICY_LEGACY_RULES.parent.mkdir(parents=True, exist_ok=True)
        jc.POLICY_LEGACY_RULES.write_text(json.dumps({"rules": [
            {"match": "*", "level": "allow"}, {"match": "terminal", "level": "confirm", "timeout": 60},
            {"match": "image_generate", "level": "deny"}]}))
        self.assertTrue(jc.ensure_policy_rules())
        d = json.loads(jc.POLICY_RULES.read_text())
        self.assertEqual([r["match"] for r in d["rules"]], ["image_generate", "terminal"])   # A8: deny vor confirm
        self.assertEqual(d["_migrated_not_taken"], [{"match": "*", "level": "allow"}])

    def test_kein_symlink_als_ziel(self):
        jc.POLICY_DIR.mkdir(parents=True, exist_ok=True)
        os.symlink(T / "woanders.json", jc.POLICY_RULES)
        try:
            self.assertFalse(jc.ensure_policy_rules())
            self.assertFalse((T / "woanders.json").exists())
        finally:
            jc.POLICY_RULES.unlink()


if __name__ == "__main__":
    unittest.main()


class HookAllowlistUeberDateidienst(unittest.TestCase):
    """Laufzeittest v0.7.8: Das Panel (nuorb, ohne Rechte in /opt/data) schaltete den Werkzeugmodus um und scheiterte mit
    500 an der Hook-Allowlist (PermissionError). Im Panel geht das Schreiben jetzt über adm.atomic_write (nuorb-hfs)."""

    def test_schreiben_ueber_uebergebene_funktion(self):
        from _lade import temp_ordner
        home = Path(temp_ordner("allowlist"))
        geschrieben = []
        jc.allow_policy_hooks(home, write=lambda p, text: geschrieben.append((p, json.loads(text))))
        self.assertEqual(len(geschrieben), 1)
        p, d = geschrieben[0]
        self.assertEqual(p, home / "shell-hooks-allowlist.json")
        self.assertEqual(sorted(e["event"] for e in d["approvals"]), ["post_tool_call", "pre_tool_call"])
        self.assertFalse((home / "shell-hooks-allowlist.json").exists())   # nicht direkt geschrieben

    def test_panel_nutzt_den_dateidienst(self):
        src = (APP / "admin_main.py").read_text()
        self.assertIn("jc.allow_policy_hooks(adm.HERMES_HOME, write=adm.atomic_write, mode=new[\"mode\"])", src)
        self.assertNotIn("jc.allow_policy_hooks()", src)
