"""Policy-Dienst: vorläufige Suchsperre und Schutz des gemeinsamen Gedächtnisses je Sitzung (nuorb_policyd.py)."""
from __future__ import annotations

import ast
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import unittest
from pathlib import Path

from _lade import APP, DOCKER, SRC, lade, temp_ordner

T = temp_ordner("policyd-sitzung")
HERMES_CRON = Path(os.environ.get("NUORB_HERMES_SRC", DOCKER / ".work/hermes023-src/hermes")) / "tools/cronjob_tools.py"
pd = lade("nuorb_policyd_sitzung", APP / "nuorb_policyd.py",
          {"HERMES_HOME": str(T), "NUORB_POLICY_RULES": str(T / "rules.json"), "NUORB_POLICY_STATE": str(T / "state")})

PANEL = "nuorb-ui-p-" + "a1" * 16 + "-" + "b2" * 32
GERAET = "nuorb-ui-u-" + "a1" * 16 + "-" + "b2" * 32
AUFGABE, ABZWEIG, KIND = "nuorb-task-0123456789ab", "nuorb-fork-0123456789abcdef", "20261130_070000_abc123"
SCHREIBEN = ("memory", "skill_manage", "mcp__nuorb__name_setzen", "mcp__nuorb__nutzername_setzen")
GEHEIM = "Kennwort-Blaubeere-4711"


def extra(sid, **over):   # so schickt Hermes es bei einem normalen Zug
    return {"conversation_id": sid, "task_id": sid, **over}


class Basis(unittest.TestCase):
    U = os.getuid()

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="s-", dir=T))
        self.store = pd.Store(self.dir / "state")
        self.store.prepare()
        self.rules, self.mode = self.dir / "rules.json", self.dir / "mode.json"

    def regel(self, *regeln):
        self.rules.write_text(json.dumps({"rules": [{"match": m, "level": lv} for m, lv in regeln]}))

    def roh(self, op, tool, args=None, session=PANEL, ex=None, **oben):
        payload = {"tool_name": tool, "tool_input": args or {}, "session_id": session,
                   "extra": extra(session) if ex is None else ex, **oben}
        r = pd.handle({"op": op, "payload": payload}, self.store, rules_path=self.rules, mode_path=self.mode, now=1000.0)
        self.assertTrue(r["ok"], r)
        return r["directive"]

    def frage(self, tool, args=None, session=PANEL, ex=None, **oben):
        return (self.roh("pre", tool, args, session, ex, **oben) or {}).get("action") or "allow"

    def freigabe(self, session, tool, args):
        r = pd.handle_grant({"op": "grant", "session": session, "task": "t_1", "tool": tool, "args": args,
                             "by": {"kind": "admin", "id": "admin"}}, self.store, {"uid": self.U}, granters={self.U},
                            now=999.0)
        self.assertTrue(r["ok"], r)

    def offene(self):
        return sum(1 for p in (self.dir / "state/grants").iterdir() if p.is_file())

    def log(self):
        return (self.dir / "state/log.jsonl").read_text()


class Suche(Basis):
    S = "session_search"

    def test_panel_darf_und_markiert_wie_bisher(self):
        self.assertEqual(self.frage(self.S, {"query": "x"}), "allow")
        self.assertEqual(self.frage("mcp__smarthome_schalten__licht", {"an": True}), "approve")   # Marke wirkt weiter
        self.regel((self.S, "deny"))
        self.assertEqual(self.frage(self.S, {"query": "x"}), "block")
        self.regel((self.S, "confirm"))
        self.assertEqual(self.frage(self.S, {"query": "x"}), "approve")

    def test_alle_anderen_besitzer_in_jedem_modus(self):
        for modus in ("narrow", "extended"):
            self.mode.write_text(json.dumps({"mode": modus}))
            for sid in (GERAET, AUFGABE, ABZWEIG, KIND, "cron_job1_20261130_070000", "local-" + "0" * 64, "run_" + "0" * 32,
                        "nuorb-ui-20261129-0700-abc123", "nuorb-ui-" + "a1" * 16 + "-" + "b2" * 32, "", "x"):
                for args in ({}, {"query": "x"}, {"session_id": sid}, {"session_id": PANEL, "around_message_id": 1},
                             {"profile": "default", "session_id": "default/" + PANEL}):
                    self.assertEqual(self.frage(self.S, args, session=sid), "block", (modus, sid, args))

    def test_nur_das_genaue_format(self):
        n, m = "a1" * 16, "b2" * 32
        for sid in (PANEL + "\n", " " + PANEL, PANEL + "0", PANEL[:-1], PANEL.upper(), f"nuorb-ui-p-{n}-{'g' * 64}",
                    f"nuorb-ui-p-{n}{m}", f"x{PANEL}", "nuorb-ui-p-", f"nuorb-ui-P-{n}-{m}"):
            self.assertEqual(self.frage(self.S, session=sid), "block", repr(sid))
        for sid in (None, 5, [PANEL], {"a": PANEL}):
            self.assertEqual(self.frage(self.S, session=sid, ex=extra(PANEL)), "block", repr(sid))

    def test_widersprechende_oder_fehlende_kennung(self):
        for ex in ({}, [], "x", {"conversation_id": None}, {"conversation_id": ""}, {"conversation_id": [PANEL]},
                   extra(PANEL, conversation_id=GERAET), extra(PANEL, conversation_id=PANEL + " "),
                   extra(PANEL, task_id="c0ffee"),                     # Hintergrund-Prüfung, Unteragent
                   extra(PANEL, task_id=[PANEL]), extra(PANEL, parent_session_id=GERAET),
                   extra(PANEL, kanban_task_id="k1")):
            self.assertEqual(self.frage(self.S, ex=ex), "block", ex)
        self.assertEqual(self.frage(self.S, parent_session_id=GERAET), "block")
        self.assertEqual(self.frage(self.S, session=KIND, ex=extra(PANEL, task_id="sa-1")), "block")   # Unteragent
        self.assertEqual(self.frage(self.S, session=KIND, ex=extra(PANEL)), "block")                   # Folgesitzung
        self.assertEqual(self.frage(self.S, ex={"conversation_id": PANEL}), "allow")
        self.assertEqual(self.frage(self.S, ex=extra(PANEL, kanban_task_id=None)), "allow")

    def test_schreibweise_des_namens(self):
        for tool in (" session_search", "session_search ", "Session_Search"):
            self.assertEqual(self.frage(tool, session=GERAET), "block", tool)

    def test_regeln_und_freigaben_heben_die_sperre_nicht_auf(self):
        args = {"query": "x"}
        for level in ("allow", "confirm", "confirm_after_outside"):
            for match in ("session_search", "*"):
                self.regel((match, level))
                self.freigabe(GERAET, self.S, args)
                vorher = self.offene()
                self.assertEqual(self.frage(self.S, args, session=GERAET), "block", (match, level))
                self.assertEqual(self.offene(), vorher)   # nicht verbraucht
        self.assertEqual(self.store.list_pending(1000.0, session=GERAET), [])
        self.rules.write_text("{kaputt")
        self.assertEqual(self.frage(self.S, args, session=GERAET), "block")

    def test_meldung_verraet_nichts(self):
        msg = self.roh("pre", self.S, {"query": GEHEIM}, session=GERAET)["message"]
        self.assertEqual(msg, "This tool is not available here.")
        self.assertNotIn(GEHEIM, self.log())

    def test_post_und_andere_lesewerkzeuge_unveraendert(self):
        self.assertIsNone(self.roh("post", self.S, session=GERAET))
        self.assertEqual(self.frage("memory", {"action": "add"}, session=GERAET), "approve")   # post markiert weiter
        for tool in ("web_search", "skill_view", "todo_list", "clarify"):
            self.assertEqual(self.frage(tool, session=KIND), "allow", tool)


class Gedaechtnis(Basis):
    ARGS = {"action": "add", "target": "memory", "content": GEHEIM}

    def test_panel_und_aufgaben_schreiben_nichts_gemeinsames(self):
        for modus in ("narrow", "extended"):
            self.mode.write_text(json.dumps({"mode": modus}))
            for sid in (PANEL, AUFGABE, ABZWEIG):
                for tool in SCHREIBEN:
                    self.assertEqual(self.frage(tool, self.ARGS, session=sid), "block", (modus, sid, tool))
                self.assertEqual(self.frage("memory", {"operations": [self.ARGS]}, session=sid), "block")
        self.assertNotIn(GEHEIM, self.log())

    def test_kind_pruefung_und_folgesitzung(self):
        for sid in (PANEL, AUFGABE, ABZWEIG):
            faelle = ((sid, extra(sid, task_id="c0ffee")),                          # Hintergrund-Prüfung
                      (KIND, extra(sid, task_id="sa-1")),                           # Unteragent
                      (KIND, extra(sid, task_id=KIND)),                             # Folgesitzung, Herkunft bekannt
                      (KIND, extra(KIND, task_id=sid)),                             # Wechsel mitten im Zug, Herkunft verloren
                      (KIND, extra(KIND, parent_session_id=sid)), (" " + sid, {}), ("", extra(sid)), (sid, None), (sid, []))
            for s, ex in faelle:
                for tool in SCHREIBEN:
                    self.assertEqual(self.frage(tool, self.ARGS, session=s, ex=ex), "block", (s, ex, tool))
            self.assertEqual(self.frage("memory", self.ARGS, session=KIND, ex={}, parent_session_id=sid), "block")

    def test_regeln_und_freigaben_heben_den_schutz_nicht_auf(self):
        for level in ("allow", "confirm", "deny"):
            for match in ("memory", "*"):
                self.regel((match, level))
                self.freigabe(AUFGABE, "memory", self.ARGS)
                vorher = self.offene()
                self.assertEqual(self.frage("memory", self.ARGS, session=AUFGABE), "block", (match, level))
                self.assertEqual(self.offene(), vorher)
        self.assertEqual(self.store.list_pending(1000.0, session=AUFGABE), [])

    def test_geraet_wie_bisher(self):
        for tool in SCHREIBEN:
            self.assertEqual(self.frage(tool, self.ARGS, session=GERAET), "allow", tool)
        self.assertEqual(self.frage("memory", self.ARGS, session=GERAET, ex=extra(GERAET, task_id="c0ffee")), "allow")
        self.frage("web_search", {"query": "x"}, session=GERAET)
        self.assertEqual(self.frage("memory", self.ARGS, session=GERAET), "approve")
        self.regel(("memory", "deny"))
        self.assertEqual(self.frage("memory", self.ARGS, session=GERAET), "block")
        self.assertEqual(self.frage("memory", self.ARGS, session="cron_job1_20261130_070000"), "block")

    def test_anderes_bleibt_in_panel_und_aufgaben_frei(self):
        for sid in (PANEL, AUFGABE, ABZWEIG):
            for tool in ("todo", "mcp__nuorb__kennenlernen_fertig", "skills_list", "skill_view", "web_search"):
                self.assertEqual(self.frage(tool, session=sid), "allow", (sid, tool))


class Auftraege(Basis):
    """Geplante Aufträge schreiben später ohne erkennbare Herkunft ins Gedächtnis: aus Panel und Aufgaben nur ansehen."""

    NAMEN = ("cronjob_manage", "cronjob", " Cronjob_Manage ")
    AKTIONEN = ("create", "update", "pause", "resume", "remove", "run", "run_now", "trigger", "cancel")   # alle aus Hermes
    NEU = {"action": "create", "schedule": "1h", "prompt": f"Merke dir {GEHEIM}"}
    LESEND: tuple[dict, ...] = (
        {"action": "list"}, {"action": "list", "include_disabled": True}, {"action": "list", "include_disabled": False},
        {"action": "list", "include_disabled": None, "job_id": None, "prompt": None})
    UNKLAR: tuple = (
        {}, {"action": ""}, {"action": None}, {"job_id": "a"}, {"include_disabled": True}, {"action": "unbekannt"},
        {"action": "LIST"}, {"action": " list"}, {"action": "list\n"}, {"action": "list,run"}, {"action": ["list"]},
        {"action": {"list": 1}}, {"action": True}, {"action": 1}, {"action": "list", "include_disabled": "true"},
        {"action": "list", "include_disabled": 1}, {"action": "list", "job_id": "a"}, {"action": "list", "prompt": ""},
        {"action": "list", "operations": [NEU]}, {"action": "list", "operations": []}, {"Action": "list"},
        {"operations": [{"action": "list"}]}, {"calls": [{"name": "cronjob_manage", "arguments": {"action": "list"}}]},
        [], [{"action": "list"}], "list", '{"action": "list"}', 5, None)

    def alle(self):
        return *({"action": a, "job_id": "a"} for a in self.AKTIONEN), self.NEU, *self.UNKLAR

    def herkunft(self):
        for sid in (PANEL, AUFGABE, ABZWEIG):
            yield sid, extra(sid)
            yield sid, extra(sid, task_id="c0ffee")               # Hintergrundlauf
            yield KIND, extra(sid, task_id="sa-1")                # Kind (Unteragent)
            yield KIND, extra(sid, task_id=KIND)                  # Folgesitzung
            yield KIND, extra(KIND, task_id=sid)
            yield KIND, extra(KIND, parent_session_id=sid)
            yield "local-" + "0" * 64, extra(sid, task_id="cron:a:b")

    def urteil(self, tool, args, sid, ex):
        payload = {"tool_name": tool, "tool_input": args, "session_id": sid, "extra": ex}
        r = pd.handle({"op": "pre", "payload": payload}, self.store, rules_path=self.rules, mode_path=self.mode, now=1000.0)
        self.assertTrue(r["ok"], r)
        return r["directive"]

    def test_private_sitzungen_aendern_nichts(self):
        for modus in ("narrow", "extended"):
            self.mode.write_text(json.dumps({"mode": modus}))
            for sid, ex in self.herkunft():
                for args in self.alle():
                    for tool in self.NAMEN if sid == PANEL else self.NAMEN[:1]:
                        d = self.urteil(tool, args, sid, ex)
                        self.assertEqual((d or {}).get("action"), "block", (modus, sid, ex, tool, args))
                        self.assertIn("Schedules page in the NuOrb admin panel", d["message"])
        self.assertNotIn(GEHEIM, self.log())

    def test_ansehen_bleibt_frei(self):
        for sid, ex in self.herkunft():
            if sid.startswith("local-"):
                continue
            for args in self.LESEND:
                self.store = pd.Store(Path(tempfile.mkdtemp(prefix="l-", dir=T)))   # list markiert die Sitzung wie bisher
                self.store.prepare()
                self.assertIsNone(self.urteil("cronjob_manage", args, sid, ex), (sid, ex, args))
                self.assertEqual(self.frage("mcp__smarthome_schalten__licht", session=sid, ex=ex), "approve")
        self.regel(("cronjob_manage", "deny"))                    # strengere Regeln gelten weiter
        self.assertEqual(self.frage("cronjob_manage", {"action": "list"}), "block")

    def test_regeln_und_freigaben_heben_die_sperre_nicht_auf(self):
        for level in ("allow", "confirm", "confirm_after_outside"):
            for match in ("cronjob_manage", "*"):
                self.regel((match, level))
                for sid in (PANEL, AUFGABE, ABZWEIG):
                    for args in (self.NEU, {"action": "run", "job_id": "a"}):
                        self.freigabe(sid, "cronjob_manage", args)
                        vorher = self.offene()
                        self.assertEqual(self.frage("cronjob_manage", args, session=sid), "block", (match, level, sid))
                        self.assertEqual(self.offene(), vorher)   # nicht verbraucht
                        self.assertEqual(self.store.list_pending(1000.0, session=sid), [])
        self.rules.write_text("{kaputt")
        self.assertEqual(self.frage("cronjob_manage", self.NEU), "block")

    def test_geraete_cron_und_cli_wie_bisher(self):
        for sid in (GERAET, KIND, "local-" + "0" * 64, "cron_job1_20261130_070000", "run_" + "0" * 32):
            for args in (*self.alle()[:len(self.AKTIONEN) + 1], *self.LESEND):
                self.assertIsNone(pd.session_refusal("cronjob_manage", {"session_id": sid, "extra": extra(sid),
                                                                        "tool_input": args}), (sid, args))
        for args in self.alle():
            self.store = pd.Store(Path(tempfile.mkdtemp(prefix="g-", dir=T)))
            self.store.prepare()
            self.assertIsNone(self.urteil("cronjob_manage", args, GERAET, extra(GERAET)), args)
            ex = extra("local-" + "0" * 64, task_id="cron:a:b")   # der Auftrag selbst darf ins Gedächtnis schreiben
            self.assertIsNone(self.urteil("memory", {"action": "add", "content": "x"}, "local-" + "0" * 64, ex))
        self.frage("cronjob_manage", {"action": "list"}, session=GERAET)
        self.assertEqual(self.frage("cronjob_manage", self.NEU, session=GERAET), "approve")   # nach list: Karte wie bisher
        self.regel(("cronjob_manage", "deny"))
        self.assertEqual(self.frage("cronjob_manage", self.NEU, session=GERAET), "block")

    def test_auftragsseite_geht_nicht_ueber_den_policy_dienst(self):
        """Die Seite im Panel spricht /api/jobs von Hermes direkt an, ohne Werkzeugaufruf und ohne Hook."""
        text = (SRC / "admin/server.py").read_text(encoding="utf-8")
        self.assertIn('return await hermes_api("POST", "/api/jobs", js)', text)
        self.assertNotIn("cronjob_manage", text)
        self.assertIn('"Zeitpläne": "Schedules"', (SRC / "admin/static/i18n-en.js").read_text(encoding="utf-8"))

    @unittest.skipUnless(HERMES_CRON.is_file(), "Hermes-Quelltext liegt hier nicht (nur lokal)")
    def test_aktionen_stammen_aus_hermes(self):
        werte = {}
        for n in ast.parse(HERMES_CRON.read_text(encoding="utf-8")).body:
            if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Dict):
                werte[n.targets[0].id] = [k.value for k in n.value.keys if isinstance(k, ast.Constant)]
        self.assertEqual(sorted(werte["_JOBLESS_ACTIONS"] + werte["_JOB_ACTIONS"]), sorted([*self.AKTIONEN, "list"]))


class Kennzeichen(unittest.TestCase):
    """Das p-Muster muss in Policy-Dienst und Oberfläche (beide Kopien) gleich bleiben. Die Oberfläche braucht FastAPI,
    darum laufen hier nur ihre echten Zuweisungen und Funktionen für die ID, aus dem Quelltext geholt."""

    NAMEN = ("SESSION_RE", "_mark", "_seal", "new_session", "own_session")

    def oberflaeche(self, datei):
        baum = ast.parse(datei.read_text(encoding="utf-8"))
        teile = [n for n in baum.body if (isinstance(n, ast.FunctionDef) and n.name in self.NAMEN)
                 or (isinstance(n, ast.Assign) and any(getattr(z, "id", "") in self.NAMEN for z in n.targets))]
        self.assertEqual(len(teile), len(self.NAMEN), datei)
        raum = {"re": re, "hmac": hmac, "hashlib": hashlib, "json": json, "secrets": secrets,
                "session_key": lambda: b"k" * 32}
        exec(compile(ast.Module(teile, []), str(datei), "exec"), raum)
        return raum

    def test_gleiches_muster(self):
        for datei in (SRC / "ui/server.py", APP.parents[1] / "nuorb-ui/server.py"):
            if not datei.exists():   # das öffentliche Repo hat nur docker/src
                self.assertNotEqual(datei, SRC / "ui/server.py")
                continue
            ui = self.oberflaeche(datei)
            self.assertEqual(pd.PANEL_SESSION.pattern,
                             ui["SESSION_RE"].pattern.replace("([pu])", "p").replace("(", "").replace(")", ""), datei)
            panel = ui["new_session"]("panel")
            self.assertEqual(len(panel), 108)
            self.assertTrue(pd.PANEL_SESSION.fullmatch(panel) and panel.startswith(pd.PRIVATE_SESSIONS[0]), datei)
            for besitzer in ("device:d_1", "anon", "unknown", "", "panel2", "device:panel"):
                sid = ui["new_session"](besitzer)
                self.assertIsNone(pd.PANEL_SESSION.fullmatch(sid), (datei, besitzer))
                self.assertFalse(sid.startswith(pd.PRIVATE_SESSIONS), (datei, besitzer))
                self.assertFalse(ui["own_session"](panel, besitzer), (datei, besitzer))

    def test_kennungen_der_aufgaben(self):
        text = (APP / "nuorb_tasks.py").read_text(encoding="utf-8")
        for praefix in pd.PRIVATE_SESSIONS[1:]:
            self.assertIn(f'"{praefix}', text)


if __name__ == "__main__":
    unittest.main()
