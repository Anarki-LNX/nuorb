"""Review Gate E (docs/ngen/p0/review-gate-e.md): E1 bis E8, P1 und P2 in nuorb_policyd.py und nuorb_coding.py.

E1 wird zusätzlich gegen die echte Hermes-Funktion geprüft (tools/delegate_tool_tasks.py, nur lesend geladen): Jede
Form, die die Policy erlaubt, darf in Hermes höchstens so viele Kinder ergeben, wie die Policy zählt. Die Quelle kommt
aus NUORB_HERMES_SRC, /opt/hermes oder der nicht versionierten Kopie im Hauptrepo. Fehlt sie (CI), laufen nur die
festen Fälle.
"""
from __future__ import annotations

import importlib.util
import itertools
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _lade import APP, DOCKER, lade, temp_ordner

T = temp_ordner("gatee-review")
ENV = {"HERMES_HOME": str(T), "NUORB_POLICY_RULES": str(T / "pol/rules.json"), "NUORB_POLICY_STATE": str(T / "pol/state")}
pd = lade("nuorb_policyd_gatee_review", APP / "nuorb_policyd.py", ENV)
co = lade("nuorb_coding_gatee_review", APP / "nuorb_coding.py", {})

VIER = [{"goal": f"Teilaufgabe Nummer {i} erledigen"} for i in range(4)]


def hermes_tasks():
    """Das echte Hermes-Modul zur Aufgabenliste oder None."""
    orte = [Path(p) for p in (os.environ.get("NUORB_HERMES_SRC", ""), "/opt/hermes") if p]
    orte += [p / "docker/.work/v078/gatee/hermes-src" for p in DOCKER.resolve().parents]
    for ort in orte:
        datei = ort / "tools/delegate_tool_tasks.py"
        if datei.is_file():
            spec = importlib.util.spec_from_file_location("hermes_delegate_tool_tasks", datei)
            assert spec is not None and spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    return None


class Basis(unittest.TestCase):
    CODE = os.getuid() + 7

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="gr-", dir=T))
        self.store = self.neuer_store()
        self.rules, self.mode = self.dir / "rules.json", self.dir / "mode.json"
        self.alt = pd.coding_uids
        pd.coding_uids = lambda: frozenset({self.CODE})
        self.now = 1_800_000_000.0

    def tearDown(self):
        pd.coding_uids = self.alt

    def neuer_store(self):
        s = pd.Store(self.dir / "state")
        s.prepare()
        return s

    def regel(self, *regeln: dict[str, Any]):
        self.rules.write_text(json.dumps({"rules": list(regeln)}))

    def budget(self, n: int = 1, level: str = "allow"):
        self.regel({"match": "delegate_task", "level": level, "budget": n})

    def frage(self, args, *, tool="delegate_task", conv="c1", uid=None, op="pre", store=None):
        return pd.handle({"op": op, "payload": {"tool_name": tool, "tool_input": args, "session_id": conv,
                                                "extra": {"conversation_id": conv}}},
                         store or self.store, {"uid": self.CODE if uid is None else uid, "pid": 1},
                         rules_path=self.rules, mode_path=self.mode, now=self.now)

    def aktion(self, args, **kw):
        r = self.frage(args, **kw)
        self.assertTrue(r["ok"], r)
        return (r["directive"] or {}).get("action") or "allow"

    def grund(self):
        return json.loads((self.dir / "state/log.jsonl").read_text().splitlines()[-1])["reason"]


class E1Formen(Basis):
    ERLAUBT = [({"goal": "x"}, 1), ({"goal": "x", "context": "y"}, 1), ({"action": "spawn", "goal": "x"}, 1),
               ({"action": None, "goal": "x", "tasks": None}, 1), ({"tasks": VIER}, 4), ({"tasks": VIER[:1]}, 1),
               ({"tasks": [{"goal": "Aufgabe eins erledigen", "context": None}]}, 1),
               ({"action": "list"}, 0), ({"action": "stop", "subagent_id": "sa-0-1"}, 0)]
    GESPERRT = [
        {}, {"goal": ""}, {"goal": "  "}, {"goal": 1}, {"goal": ["x"]}, {"goal": True},
        {"goal": "x", "tasks": json.dumps(VIER)}, {"tasks": json.dumps(VIER)}, {"goal": "x", "tasks": ""},
        {"goal": "x", "tasks": VIER}, {"goal": "x", "tasks": []}, {"context": "y", "tasks": VIER},
        {"goal": "x", "tasks": {"goal": "y"}}, {"goal": "x", "tasks": 0}, {"goal": "x", "tasks": False}, {"tasks": []},
        {"tasks": ["x"]}, {"tasks": [None]}, {"tasks": [{}]}, {"tasks": [{"goal": ""}]}, {"tasks": [{"goal": 1}]},
        {"tasks": [{"goal": "x", "context": 1}]}, {"tasks": [VIER]}, {"goal": "x", "context": {"a": 1}},
        {"action": 0, "goal": "x"}, {"action": False, "goal": "x"}, {"action": "", "goal": "x"}, {"action": [], "goal": "x"},
        {"action": ["spawn"], "goal": "x"}, {"action": "SPAWN", "goal": "x"}, {"action": " spawn", "goal": "x"},
        {"action": "spawn​", "goal": "x"}, {"action": "fork", "goal": "x"}, {"action": "LIST "},
        {"action": "list", "goal": "x"}, {"action": "list", "tasks": VIER}, {"action": "stop"},
        {"action": "stop", "subagent_id": 3}, {"action": "stop", "subagent_id": "a", "message": "m"},
        {"action": "steer", "subagent_id": "a", "message": "m"}, {"action": "continue", "subagent_id": "a", "message": "m"},
        {"goal": "x", "subagent_id": "a"}, {"goal": "x", "message": "m"},
    ]

    def test_umgehung_mit_json_text(self):   # der Nachweis aus dem Review
        self.budget(1)
        self.assertEqual(self.aktion({"goal": "x", "tasks": json.dumps(VIER)}), "block")

    def test_feste_formen(self):
        for args, n in self.ERLAUBT:
            self.assertEqual(pd.delegate_spawns(args), n, args)
        for args in self.GESPERRT:
            self.assertIsNone(pd.delegate_spawns(args), args)
            self.budget(10)
            self.assertEqual(self.aktion(args, conv=f"c{len(str(args))}"), "block", args)

    def test_gegen_echtes_hermes(self):
        m = hermes_tasks()
        if m is None:
            self.skipTest("keine Hermes-Quelle (NUORB_HERMES_SRC, /opt/hermes, Kopie im Hauptrepo)")
        # die Umgehung gibt es in dieser Hermes-Version wirklich (sonst prüft der Vergleich nichts)
        self.assertEqual(len(m._normalize_task_list("x", None, json.dumps(VIER), None, "leaf", 10)[0]), 4)
        fehlt = object()
        goals = [fehlt, None, "", " ", "x", "Ein langes Ziel", 1, True, ["x"], {"a": 1}]
        tasks = [fehlt, None, "", "[]", json.dumps(VIER), json.dumps(VIER[0]), [], VIER, VIER[:1], tuple(VIER), [VIER],
                 ["x"], [{}], [{"goal": ""}], [{"goal": "Ein langes Ziel", "role": "orchestrator"}], {"goal": "x"}, 0, False, 1]
        actions = [fehlt, None, "", "spawn", "SPAWN", " spawn ", 0, False, 1, []]
        erlaubt = 0
        for g, t, a in itertools.product(goals, tasks, actions):
            args = {k: v for k, v in (("goal", g), ("tasks", t), ("action", a)) if v is not fehlt}
            n = pd.delegate_spawns(args)
            if n is None:
                continue
            erlaubt += 1
            liste, fehler = m._normalize_task_list(args.get("goal"), None, args.get("tasks"), None, "leaf", 10)
            self.assertEqual(0 if fehler else len(liste), n, args)
        self.assertGreater(erlaubt, 5)


class E2Felder(Basis):
    def test_bilder_und_unbekannte_felder_gesperrt(self):
        self.budget(5)
        for extra in ({"images": ["/opt/coding/ssh/sandbox-ed25519"]}, {"images": []}, {"images": None},
                      {"output_schema": {"$ref": "http://192.168.1.50/x"}}, {"role": "orchestrator"}, {"background": True},
                      {"max_iterations": 999}, {"profile": "x"}, {"acp_command": "sh"}, {"neu": None}):
            self.assertEqual(self.aktion({"goal": "Ein langes Ziel", **extra}), "block", extra)
        for extra in ({"images": "http://192.168.1.50/x.png"}, {"output_schema": {}}, {"group": "a"}, {"toolsets": ["web"]},
                      {"model": "x"}, {"base_url": "http://x"}, {"acp_args": []}, {"role": "orchestrator"}, {1: 2}):
            self.assertEqual(self.aktion({"tasks": [{"goal": "Ein langes Ziel", **extra}]}), "block", extra)
        self.assertIn("form", self.grund())

    def test_bildmodus_text_im_profil_und_guard(self):
        cfg = co.render_config()
        self.assertEqual(cfg["agent"]["image_input_mode"], "text")
        for wert in ("native", "auto", None, "TEXT", True):
            self.assertTrue(co.config_problems({**cfg, "agent": {**cfg["agent"], "image_input_mode": wert}}, 0), wert)
        ohne = {k: v for k, v in cfg["agent"].items() if k != "image_input_mode"}
        self.assertTrue(co.config_problems({**cfg, "agent": ohne}, 0))


class E3NurCoding(Basis):
    def sprache(self, modus="extended", marke=True, conv="v1"):
        self.mode.write_text(json.dumps({"mode": modus}))
        if marke:
            self.frage({"url": "https://example.com"}, tool="web_extract", conv=conv, uid=os.getuid(), op="post")
        return self.aktion({"goal": "x"}, conv=conv, uid=os.getuid())

    def test_budget_regel_lockert_sprache_nie(self):
        self.regel()
        self.assertEqual(self.sprache(), "approve")
        self.budget(3)
        self.assertEqual([self.sprache(conv="v2") for _ in range(3)], ["approve"] * 3)
        self.assertEqual(self.sprache(modus="narrow", conv="v3"), "block")

    def test_budget_regel_mit_strenger_stufe_bleibt_streng(self):
        # nur überspringen würde lockern: es gilt die strengere Stufe
        self.budget(3, "deny")
        self.assertEqual(self.sprache(marke=False, conv="v4"), "block")
        self.budget(3, "confirm")
        self.assertEqual(self.sprache(marke=False, conv="v5"), "approve")
        self.regel({"match": "delegate_task", "level": "confirm", "budget": 2}, {"match": "*", "level": "allow"})
        self.assertEqual(self.sprache(marke=False, conv="v6"), "approve")

    def test_naechste_regel_gilt_ausserhalb_coding(self):
        self.regel({"match": "delegate_task", "level": "allow", "budget": 2}, {"match": "delegate_*", "level": "deny"})
        self.assertEqual(self.sprache(marke=False, conv="v7"), "block")
        self.assertEqual(self.aktion({"goal": "x"}, conv="code"), "allow")   # im Coding zählt die erste Regel


class E6Zaehler(Basis):
    def datei(self) -> Path:
        return self.dir / "state" / "delegations.json"

    def test_uebersteht_neustart(self):
        self.budget(1)
        self.assertEqual(self.aktion({"goal": "x"}), "allow")
        self.assertEqual(self.aktion({"goal": "x"}, store=self.neuer_store()), "block")
        self.assertIn("1 of 1", self.grund())

    def test_grenze_je_stunde_und_tag_ueber_unterhaltungen(self):
        self.budget(10)
        for i in range(pd.DELEGATE_HOUR_MAX):
            self.assertEqual(self.aktion({"goal": "x"}, conv=f"h{i}"), "allow", i)
        self.assertEqual(self.aktion({"goal": "x"}, conv="neu"), "block")
        self.assertIn("hour", self.grund())
        self.assertEqual(self.aktion({"goal": "x"}, conv="neu", store=self.neuer_store()), "block")
        tag = pd.DELEGATE_HOUR_MAX
        while tag < pd.DELEGATE_DAY_MAX:
            self.now += 3601
            for i in range(min(pd.DELEGATE_HOUR_MAX, pd.DELEGATE_DAY_MAX - tag)):
                self.assertEqual(self.aktion({"goal": "x"}, conv=f"t{tag}"), "allow", (tag, i))
                tag += 1
        self.now += 3601
        self.assertEqual(self.aktion({"goal": "x"}, conv="spaet"), "block")
        self.assertIn("day", self.grund())
        self.now += 86401
        self.assertEqual(self.aktion({"goal": "x"}, conv="morgen"), "allow")

    def test_zurueckgestellte_uhr_gibt_nichts_frei(self):
        self.budget(1)
        self.assertEqual(self.aktion({"goal": "x"}), "allow")
        self.now -= 10 * 86400
        self.assertEqual(self.aktion({"goal": "x"}), "block")
        self.assertEqual(self.aktion({"goal": "x"}, conv="andere"), "allow")
        self.assertEqual(self.store.delegations(self.now, ["andere"])["hour"], 2)   # künftige Einträge zählen mit

    def test_vorspringende_uhr_wie_dokumentiert(self):
        # coding-sandbox.md, „Uhr“: Buchen während des Vorsprungs löscht alte Einträge endgültig, neue zählen lange weiter
        self.budget(1)
        start = self.now
        self.assertEqual(self.aktion({"goal": "x"}), "allow")
        self.now = start + 400 * 86400
        self.assertEqual(self.aktion({"goal": "x"}, conv="vorgesprungen"), "allow")
        self.now = start
        self.assertEqual(self.aktion({"goal": "x"}), "allow")
        self.now = start + 90 * 86400
        self.assertEqual(self.aktion({"goal": "x"}, conv="vorgesprungen"), "block")
        self.assertGreaterEqual(self.store.delegations(self.now, ["neu"])["hour"], 1)

    def test_budget_je_unterhaltung_kommt_erst_nach_der_frist_zurueck(self):
        self.budget(1)
        self.assertEqual(self.aktion({"goal": "x"}), "allow")
        self.now += pd.DELEGATE_CONV_TTL - 10
        self.assertEqual(self.aktion({"goal": "x"}), "block")
        self.now += 20
        self.assertEqual(self.aktion({"goal": "x"}), "allow")

    def test_kaputt_oder_fremd_sperrt_und_bleibt_liegen(self):
        self.budget(5)
        self.assertEqual(self.aktion({"goal": "x"}), "allow")
        gut = self.datei().read_text()
        for schlecht in ("", "{", "[]", "{}", '{"v": 2, "conv": {}, "log": []}', '{"v": 1, "conv": [], "log": []}',
                         '{"v": 1, "conv": {"a": {"n": -1, "t": 1}}, "log": []}', '{"v": 1, "conv": {}, "log": [[1, true]]}',
                         '{"v": 1, "conv": {}, "log": [[NaN, 1]]}', '{"v": 1, "conv": {"x": {"n": 1, "t": 1}}, "log": []}',
                         "[" * 100000, " " * (pd.DELEGATE_FILE_MAX + 1)):
            self.datei().write_text(schlecht)
            self.assertEqual(self.aktion({"goal": "x"}, conv="k"), "block", schlecht[:40])
            self.assertIn("counter", self.grund())
            self.assertEqual(self.datei().read_text(), schlecht)   # nie überschrieben
        self.datei().write_text(gut)
        self.assertEqual(self.aktion({"goal": "x"}, conv="k"), "allow")
        for modus in (0o666, 0o620):
            self.datei().chmod(modus)
            self.assertEqual(self.aktion({"goal": "x"}, conv="k2"), "block", oct(modus))
        self.datei().chmod(0o600)
        os.link(self.datei(), self.dir / "state/hart")             # zweiter Name: nicht eindeutig
        self.assertEqual(self.aktion({"goal": "x"}, conv="k3"), "block")
        (self.dir / "state/hart").unlink()
        ziel = self.dir / "ziel.json"
        ziel.write_text(gut)
        self.datei().unlink()
        self.datei().symlink_to(ziel)
        self.assertEqual(self.aktion({"goal": "x"}, conv="k4"), "block")
        self.assertEqual(ziel.read_text(), gut)
        self.datei().unlink()
        os.mkfifo(self.datei(), 0o600)                             # darf den Dienst nicht anhalten
        self.assertEqual(self.aktion({"goal": "x"}, conv="k5"), "block")

    def test_schreibfehler_sperrt(self):
        self.budget(5)
        alt = os.replace

        def kaputt(*a, **k):
            raise OSError(28, "voll")
        pd.os.replace = kaputt
        try:
            self.assertEqual(self.aktion({"goal": "x"}), "block")
            self.assertIn("counter", self.grund())
        finally:
            pd.os.replace = alt
        self.assertEqual([p.name for p in (self.dir / "state").iterdir() if "delegations" in p.name and p != self.datei()], [])
        self.assertEqual(self.aktion({"goal": "x"}), "allow")

    def test_begrenzte_groesse_sperrt_statt_zu_vergessen(self):
        self.budget(10)
        alt = pd.DELEGATE_CONV_MAX
        pd.DELEGATE_CONV_MAX = 3
        try:
            for i in range(3):
                self.assertEqual(self.aktion({"goal": "x"}, conv=f"v{i}"), "allow")
            self.assertEqual(self.aktion({"goal": "x"}, conv="v3"), "block")
            self.assertEqual(self.aktion({"goal": "x"}, conv="v0"), "allow")   # bekannte Unterhaltung geht weiter
            self.assertEqual(self.store.delegations(self.now, ["v1"])["used"], 1)
        finally:
            pd.DELEGATE_CONV_MAX = alt

    def test_groesste_datei_bleibt_lesbar(self):
        voll = {"v": 1, "conv": {f"{i:064x}": {"n": 10, "t": 1_800_000_000.123} for i in range(pd.DELEGATE_CONV_MAX)},
                "log": [[1_800_000_000.123, 10]] * pd.DELEGATE_LOG_MAX}
        self.assertLess(len(json.dumps(voll)), pd.DELEGATE_FILE_MAX)

    def test_keine_klartext_kennung_und_rechte(self):
        self.budget(5)
        self.frage({"goal": "geheimes Ziel"}, conv="unterhaltung-klar")
        text = self.datei().read_text()
        self.assertNotIn("unterhaltung-klar", text)
        self.assertNotIn("geheim", text)
        self.assertEqual(self.datei().stat().st_mode & 0o777, 0o600)

    def test_gleichzeitig_genau_die_grenze(self):
        self.budget(5)
        res: list[str] = []
        ts = [threading.Thread(target=lambda: res.append(self.aktion({"goal": "x"}))) for _ in range(24)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual((res.count("allow"), res.count("block")), (5, 19))

    def test_sperren_zaehlen_nicht_karten_schon(self):
        self.budget(1, "confirm")
        self.assertEqual(self.aktion({"tasks": VIER}), "block")
        self.assertEqual(self.aktion({"goal": "x"}), "approve")
        self.assertEqual(self.aktion({"goal": "x"}), "block")

    def test_decide_ohne_zaehler_sperrt(self):
        regeln = pd.rules_state('{"rules": [{"match": "delegate_task", "level": "allow", "budget": 3}]}')
        d = pd.decide("pre", {"tool_name": "delegate_task", "tool_input": {"goal": "x"}, "session_id": "s"},
                      rules=regeln, mode="coding", mark=None, targets=set(), now_ns=1)
        self.assertEqual(d["directive"]["action"], "block")

    def test_gruende_sind_unterscheidbar(self):
        self.regel()
        self.aktion({"goal": "x"})
        a = self.grund()
        self.budget(1)
        self.aktion({"goal": 1})
        b = self.grund()
        self.aktion({"tasks": VIER})
        c = self.grund()
        self.assertEqual(len({a, b, c}), 3)
        self.assertEqual((a, b.split(":")[0]), ("coding delegation: no budget", "coding delegation"))


class Profil(unittest.TestCase):
    """E4, E5, P1 und P2 in nuorb_coding.py."""

    def test_e4_schalter(self):
        for wert, n in (("1", 1), ("4", 4), (" 2 ", 2), ("²", 0), ("٣", 0), ("04", 0), ("+1", 0), ("1.0", 0), ("5", 0),
                        ("0", 0), ("", 0), ("9" * 5000, 0), ("1\n2", 0)):
            self.assertEqual(co.delegation_children({co.DELEGATION_ENV: wert}), n, wert[:10])

    def test_e5_block_exakt_mit_typen(self):
        aus = co.render_config()
        for extra in ({"command": "sh"}, {"max_spawn_depth": 9}, {"subagent_auto_approve": True}, {"worktree_isolation": 0}):
            self.assertTrue(co.config_problems({**aus, "delegation": {"worktree_isolation": False, **extra}}, 0), extra)
        for wert in (None, [], "x"):
            self.assertTrue(co.config_problems({**aus, "delegation": wert}, 0), wert)
        an = co.apply_delegation(co.render_config(), 2)
        self.assertEqual(co.config_problems(an, 2), [])
        for k, v in (("max_spawn_depth", True), ("max_concurrent_children", 2.0), ("auto_resume", 0), ("orchestrator_enabled", 0)):
            self.assertTrue(co.config_problems({**an, "delegation": {**an["delegation"], k: v}}, 2), (k, v))

    def test_p1_keine_dauerfreigaben(self):
        cfg = co.render_config()
        self.assertEqual(cfg["command_allowlist"], [])
        for wert in (["rm -rf"], "['x']", {"a": 1}, True, 0, ""):
            self.assertTrue(co.config_problems({**cfg, "command_allowlist": wert}, 0), wert)

    def test_p2_umgebung(self):
        self.assertEqual(co.delegation_env_problems({"PATH": "/usr/bin"}), [])
        for k, v in (("HERMES_IGNORE_USER_CONFIG", "1"), ("HERMES_IGNORE_USER_CONFIG", "0"),
                     ("DELEGATION_MAX_CONCURRENT_CHILDREN", "9"), ("DELEGATION_CHILD_TIMEOUT_SECONDS", "0"),
                     ("HERMES_DISABLE_FILE_STATE_GUARD", "1")):
            self.assertEqual(len(co.delegation_env_problems({k: v})), 1, k)
        with mock.patch.object(co.os, "geteuid", return_value=10020):   # als root lehnt guard sofort ab (Tests im Image)
            self.assertIn("HERMES_IGNORE_USER_CONFIG", " ".join(
                co.guard("/gibt/es/nicht", {"HERMES_IGNORE_USER_CONFIG": "1"}, check_service=False)))


class N6AndereQuellen(unittest.TestCase):
    """Nachreview N6: keine verwaltete Konfiguration und keine andere Konfigurationsquelle neben der geprüften Datei."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="n6-", dir=T))
        self.etc = self.dir / "hermes"
        self.home = self.dir / "home"
        self.home.mkdir()

    def probleme(self) -> list[str]:
        return co.managed_problems(self.dir, self.etc)

    def test_umgebung(self):
        for k in ("HERMES_MANAGED_DIR", "HERMES_CONFIG_BACKEND"):
            for v in ("", "file", "/tmp"):
                self.assertEqual(len(co.delegation_env_problems({k: v})), 1, (k, v))
            with mock.patch.object(co.os, "geteuid", return_value=10020):   # als root lehnt guard sofort ab
                self.assertIn(k, " ".join(co.guard("/gibt/es/nicht", {k: "x"}, check_service=False)))

    def test_normaler_ordner_des_images_bleibt_erlaubt(self):
        self.assertEqual(self.probleme(), [])
        self.etc.mkdir(mode=0o755)
        self.etc.chmod(0o755)
        (self.etc / "chromium-executable-path").write_text("/usr/bin/chromium")
        (self.etc / "image-provenance.json").write_text("{}")
        self.assertEqual(self.probleme(), [])

    def test_verwaltete_dateien_gesperrt(self):
        for name in ("config.yaml", ".env"):
            for art in ("datei", "link", "ordner"):
                etc = self.dir / f"etc-{name}-{art}"
                etc.mkdir()
                etc.chmod(0o755)
                if art == "datei":
                    (etc / name).write_text("")
                elif art == "link":
                    (etc / name).symlink_to("/gibt/es/nicht")   # könnte später gültig werden
                else:
                    (etc / name).mkdir()
                self.assertEqual(len(co.managed_problems(self.dir, etc)), 1, (name, art))

    def test_ordner_muss_echt_und_nicht_beschreibbar_sein(self):
        self.etc.mkdir()
        for modus in (0o775, 0o757):
            self.etc.chmod(modus)
            self.assertEqual(len(self.probleme()), 1, oct(modus))
        self.etc.chmod(0o755)
        link = self.dir / "link"
        link.symlink_to(self.etc)
        self.assertEqual(len(co.managed_problems(self.dir, link)), 1)
        datei = self.dir / "datei"
        datei.write_text("")
        self.assertEqual(len(co.managed_problems(self.dir, datei)), 1)

    def test_env_im_eigenen_home(self):
        env = self.home / ".env"
        env.write_text("API_SERVER_ENABLED=true\nAPI_SERVER_PORT=8643\n# HERMES_CONFIG_BACKEND=remote\nAPI_SERVER_KEY=x=HERMES_CONFIG_BACKEND\n")
        self.assertEqual(self.probleme(), [])
        for zeile in ("HERMES_CONFIG_BACKEND=remote", "export HERMES_CONFIG_BACKEND = remote", "  hermes_config_backend=x",
                      "HERMES_MANAGED_DIR=/tmp", "HERMES_IGNORE_USER_CONFIG=1", "DELEGATION_MAX_CONCURRENT_CHILDREN=9",
                      "'HERMES_CONFIG_BACKEND'=remote", "\ufeffHERMES_CONFIG_BACKEND=remote", "A=1\rHERMES_CONFIG_BACKEND=remote"):
            env.write_text(zeile + "\n", encoding="utf-8")
            self.assertEqual(len(self.probleme()), 1, repr(zeile))
        env.write_bytes(b"\xff")
        self.assertEqual(len(self.probleme()), 1)
        env.write_bytes(b"A" * (co.MAX_YAML + 1))
        self.assertEqual(len(self.probleme()), 1)


class N7Reihenfolge(Basis):
    """Nachreview N7: Regel und Form zuerst, Zähler nur bei echter Delegation, erst buchen, dann pending."""

    def setUp(self):
        super().setUp()
        self.gelesen = 0
        echt = self.store.delegations

        def zaehle(*a: Any, **k: Any) -> Any:
            self.gelesen += 1
            return echt(*a, **k)
        self.store.delegations = zaehle

    def pending(self) -> list[str]:
        return [f.name for f in (self.dir / "state/pending").glob("*.json")]

    def test_zaehler_nur_bei_echter_delegation(self):
        self.regel()
        self.assertEqual(self.aktion({"goal": "x"}), "block")
        self.regel({"match": "delegate_task", "level": "allow"})
        self.assertEqual(self.aktion({"goal": "x"}), "block")
        self.budget(3, "deny")
        self.assertEqual(self.aktion({"goal": "x"}), "block")
        self.budget(3)
        for args in ({"goal": 1}, {"goal": "x", "tasks": json.dumps(VIER)}, {"action": "steer"}):
            self.assertEqual(self.aktion(args), "block")
        for args in ({"action": "list"}, {"action": "stop", "subagent_id": "a"}):
            self.assertEqual(self.aktion(args), "allow")
        self.frage({"command": "ls"}, tool="terminal")
        self.frage({"goal": "x"}, op="post")
        self.assertEqual(self.gelesen, 0)
        self.assertFalse((self.dir / "state/delegations.json").exists())
        self.assertEqual(self.aktion({"goal": "x"}), "allow")
        self.assertGreater(self.gelesen, 0)

    def test_kaputter_zaehler_sperrt_weiter_nur_delegation(self):
        (self.dir / "state/delegations.json").write_text("{")
        self.budget(3)
        self.assertEqual(self.aktion({"goal": "x"}), "block")
        self.assertIn("counter", self.grund())
        self.assertEqual(self.aktion({"action": "list"}), "allow")

    def test_fehlgeschlagene_buchung_hinterlaesst_kein_pending_und_verbraucht_keine_freigabe(self):
        self.budget(3, "confirm")
        verbraucht: list[Any] = []
        echt = self.store.consume_grant

        def merke(*a: Any, **k: Any) -> Any:
            verbraucht.append(a)
            return echt(*a, **k)

        def kaputt(*a: Any, **k: Any) -> Any:
            raise pd.CounterError("voll")
        buche, self.store.consume_grant, self.store.book_delegations = self.store.book_delegations, merke, kaputt
        self.assertEqual(self.aktion({"goal": "x"}), "block")
        self.assertIn("counter not booked", self.grund())
        self.assertEqual((self.pending(), verbraucht), ([], []))
        self.store.book_delegations = buche
        self.assertEqual(self.aktion({"goal": "x"}), "approve")
        self.assertEqual((len(self.pending()), len(verbraucht)), (1, 1))
        self.assertEqual(self.store.delegations(self.now, ["c1"])["used"], 1)

    def freigabe(self, args: dict[str, Any], sitzung: str) -> None:
        r = pd.handle_grant({"op": "grant", "session": sitzung, "task": "t1", "tool": "delegate_task", "args": args,
                             "by": {"kind": "admin", "id": "a"}}, self.store, {"uid": 1234}, granters={1234}, now=self.now)
        self.assertTrue(r["ok"], r)

    def test_mit_freigabe_genau_einmal_gebucht(self):
        self.budget(3, "confirm")
        for sitzung in ("c1", "cron_job_1"):   # beaufsichtigt und unbeaufsichtigt
            self.freigabe({"goal": "x"}, sitzung)
            self.assertEqual(self.aktion({"goal": "x"}, conv=sitzung), "allow", sitzung)
            self.assertEqual(self.store.delegations(self.now, [sitzung])["used"], 1, sitzung)

    def test_unbeaufsichtigte_sperre_bucht_nichts(self):
        self.budget(3, "confirm")
        for _ in range(4):
            self.assertEqual(self.aktion({"goal": "x"}, conv="cron_job_2"), "block")
        self.assertFalse((self.dir / "state/delegations.json").exists())


if __name__ == "__main__":
    unittest.main()
