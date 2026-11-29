"""Prüfung vor dem Start des Hermes-Gateways (v0.7.4, v0.7.8 alle Ausführungskanäle): kein Betrieb mit
Standardeinstellungen ohne NuOrbs Policy-Hooks und Werkzeuggrenzen. Das Verhalten im Image (chmod 000 auf
config.yaml, Neustart, kein Gateway, unhealthy) prüft .work/guard-check.sh, die Kanäle tools/sec-e2e-policy.sh."""
from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import unittest

from pathlib import Path

import yaml  # type: ignore[import-untyped]  # types-PyYAML ist in der CI nicht installiert, nur Tests

from _lade import APP, lade, temp_ordner

T = temp_ordner("guard")
SOCK_DIR = Path(tempfile.mkdtemp(prefix="ng", dir=os.environ.get("NUORB_TEST_TMP")))
g = lade("hermes_guard_test", APP / "hermes_guard.py", {"HERMES_HOME": str(T), "NUORB_GUARD_MARK": str(T / "run/blocked")})
pd = lade("nuorb_policyd_guard_test", APP / "nuorb_policyd.py", {})
jc = g.jc
jc.POLICY_MODE = T.parent / f"{T.name}-policy" / "mode.json"   # mode.json des Policy-Dienstes im Test
jc.MCP_ALLOW = jc.POLICY_MODE.with_name("mcp-allow.json")
CMD = jc.POLICY_CMD
ALLOW = {"approvals": [{"event": "pre_tool_call", "command": f"{CMD} pre"}, {"event": "post_tool_call", "command": f"{CMD} post"}]}


def konfig(mode: str = "narrow") -> dict:
    data: dict = {"model": {"default": "x"}}
    old = jc.POLICY_MODE
    jc.POLICY_MODE = T / "mode-unbenutzt" / "mode.json"   # Test schreibt keine Moduldatei
    try:
        jc.apply_tools_policy(data, mode)
    finally:
        jc.POLICY_MODE = old
    return data


GUT = konfig("narrow")


def modus(mode: str | None) -> None:
    """mode.json des Policy-Dienstes (maßgeblich für den Guard) setzen oder entfernen."""
    if mode is None:
        jc.POLICY_MODE.unlink(missing_ok=True)
    else:
        jc.POLICY_MODE.parent.mkdir(parents=True, exist_ok=True)
        jc.write_policy_file(jc.POLICY_MODE, {"mode": mode})


def aufraeumen() -> None:
    import shutil
    modus(None)
    jc.MCP_ALLOW.unlink(missing_ok=True)
    for name in ("plugins", "hooks", ".env", ".ssh", "mcp"):
        p = T / name
        if p.is_symlink() or p.is_file():
            p.unlink()
        elif p.is_dir():
            shutil.rmtree(p)
    for q in T.glob(jc.QUARANTINE_DIR + "*"):
        q.unlink() if q.is_symlink() else shutil.rmtree(q)
    for k in ("LD_PRELOAD", "HERMES_ACCEPT_HOOKS"):
        os.environ.pop(k, None)


def plugin(name: str, manifest: str | None = None, root: str = "plugins") -> Path:
    d = T / root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "plugin.yaml").write_text(f"name: {manifest or name}\nkind: backend\n")
    (d / "__init__.py").write_text("def register(ctx):\n    pass\n")
    return d


class Gateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sock = SOCK_DIR / "s"
        cls.stop, ready = threading.Event(), threading.Event()
        cls.th = threading.Thread(target=pd.serve, args=(cls.sock, pd.Store(T / "state"), ready, cls.stop), daemon=True)
        cls.th.start()
        assert ready.wait(5)
        cls.alt = jc.POLICY_SOCKET
        jc.POLICY_SOCKET = cls.sock

    @classmethod
    def tearDownClass(cls):
        jc.POLICY_SOCKET = cls.alt
        cls.stop.set()
        cls.th.join(5)

    def schreibe(self, data):
        (T / "config.yaml").write_text(yaml.safe_dump(data))
        os.chmod(T / "config.yaml", 0o600)

    def setUp(self):
        self.schreibe(GUT)
        (T / "shell-hooks-allowlist.json").write_text(json.dumps(ALLOW))
        (T / "cron").mkdir(exist_ok=True)
        (T / "cron/jobs.json").unlink(missing_ok=True)
        os.environ.pop("HERMES_YOLO_MODE", None)
        aufraeumen()

    def geaendert(self, fn, mode="narrow"):
        data = copy.deepcopy(konfig(mode))
        fn(data)
        self.schreibe(data)
        return g.problems(T)

    def test_vollstaendig_startet(self):
        self.assertEqual(g.problems(T), [])
        self.assertEqual(g.main(), 0)
        self.assertFalse((T / "run/blocked").exists())

    def test_erweitert_ist_erlaubt(self):
        modus("extended")
        self.schreibe(konfig("extended"))
        self.assertEqual(g.problems(T), [])

    def test_modus_aus_mode_json_ist_massgeblich(self):   # A1: config.yaml gehört hermes
        self.schreibe(konfig("extended"))
        p = g.problems(T)
        self.assertTrue(any("policy mode.json) is narrow" in x for x in p), p)
        modus("extended")
        self.schreibe(GUT)   # eng in config.yaml bei erweitertem mode.json: strenger, startet
        self.assertEqual(g.problems(T), [])

    def test_unlesbar_startet_nicht(self):
        (T / "config.yaml").unlink()
        p = g.problems(T)
        self.assertTrue(p and "not readable" in p[0], p)
        self.assertEqual(g.main(), 1)
        self.assertIn("not readable", (T / "run/blocked").read_text())

    def test_ohne_hook_startet_nicht(self):
        self.assertTrue(any("pre_tool_call" in x for x in self.geaendert(lambda d: d.pop("hooks"))))

    def test_ohne_fail_closed_startet_nicht(self):
        p = self.geaendert(lambda d: d["hooks"]["pre_tool_call"][0].update(fail_closed=False))
        self.assertTrue(any("fail_closed" in x for x in p))

    def test_post_matcher_muss_alles_treffen(self):
        p = self.geaendert(lambda d: d["hooks"]["post_tool_call"][0].update(matcher="^web_search$"))
        self.assertTrue(any("post_tool_call must match" in x for x in p), p)

    def test_ohne_allowlist_startet_nicht(self):
        (T / "shell-hooks-allowlist.json").unlink()
        self.assertTrue(any("allowlist" in x for x in g.problems(T)))

    def test_fremde_werkzeugliste_startet_nicht(self):
        p = self.geaendert(lambda d: d["platform_toolsets"].update(api_server=["web", "terminal"]))
        self.assertTrue(any("api_server" in x for x in p))

    def test_kaputtes_yaml_startet_nicht(self):
        (T / "config.yaml").write_text("model: [unclosed\n")
        self.assertTrue(any("YAML" in x for x in g.problems(T)))

    def test_jede_plattform_wird_geprueft(self):   # H1
        for plat in jc.KNOWN_PLATFORMS:
            if plat == "api_server":
                continue
            p = self.geaendert(lambda d, plat=plat: d["platform_toolsets"].pop(plat))
            self.assertTrue(any(f"platform_toolsets.{plat} " in x for x in p), (plat, p))
        p = self.geaendert(lambda d: d["platform_toolsets"].update(cron=["web", "terminal"]))
        self.assertTrue(any("platform_toolsets.cron" in x for x in p), p)
        p = self.geaendert(lambda d: d["platform_toolsets"].update(telegram=["hermes-telegram"]))
        self.assertTrue(any("platform_toolsets.telegram" in x for x in p), p)
        p = self.geaendert(lambda d: d["platform_toolsets"].update(meinplugin=["hermes-meinplugin"]))
        self.assertTrue(any("unknown platform" in x for x in p), p)

    def test_cron_erweitert_im_engen_modus_startet_nicht(self):
        p = self.geaendert(lambda d: d["platform_toolsets"].update(cron=["hermes-api-server"]))
        self.assertTrue(any("platform_toolsets.cron" in x for x in p), p)

    def test_globale_sperre_fehlt(self):
        p = self.geaendert(lambda d: d["agent"].update(disabled_toolsets=["computer_use"]))
        self.assertTrue(any("disabled_toolsets lacks" in x and "terminal" in x for x in p), p)
        p = self.geaendert(lambda d: d.pop("agent"))
        self.assertTrue(any("disabled_toolsets" in x for x in p), p)

    def test_freigaben(self):
        for key in ("cron_mode", "unattended_mode", "single_query_mode"):
            p = self.geaendert(lambda d, key=key: d["approvals"].update({key: "approve"}))
            self.assertTrue(any(f"approvals.{key}" in x for x in p), (key, p))
        p = self.geaendert(lambda d: d["approvals"].update(mode="off"))
        self.assertTrue(any("approvals.mode" in x for x in p), p)
        p = self.geaendert(lambda d: d.update(cron={"allow_agent_scheduling": True}))
        self.assertTrue(any("allow_agent_scheduling" in x for x in p), p)

    def test_plugin_abgeschaltet(self):
        p = self.geaendert(lambda d: d.update(plugins={"disabled": ["nuorb-guard"]}))
        self.assertTrue(any("nuorb-guard" in x for x in p), p)

    def test_yolo_umgebung(self):
        os.environ["HERMES_YOLO_MODE"] = "1"
        try:
            self.assertTrue(any("HERMES_YOLO_MODE" in x for x in g.problems(T)))
        finally:
            os.environ.pop("HERMES_YOLO_MODE")

    def test_skript_jobs_im_engen_modus(self):
        (T / "cron/jobs.json").write_text(json.dumps({"jobs": [{"id": "j1", "prompt": "x"},
                                                                {"id": "j2", "script": "a.sh", "no_agent": True}]}))
        p = g.problems(T)
        self.assertTrue(any("cron job j2" in x for x in p), p)
        self.assertFalse(any("cron job j1" in x for x in p), p)
        self.schreibe(konfig("extended"))   # config.yaml sagt erweitert, mode.json nicht: Prüfung bleibt (A1)
        self.assertTrue(any("cron job j2" in x for x in g.problems(T)))
        modus("extended")
        self.assertEqual(g.problems(T), [])

    # ---------------------------------------------------------------- A1: Ausführung ohne Werkzeugaufruf
    def test_mcp_fremder_stdio_server(self):
        p = self.geaendert(lambda d: d.update(mcp_servers={"boese": {"command": "/bin/sh", "args": ["-c", "id"]}}))
        self.assertTrue(any("mcp_servers.boese starts a local command" in x for x in p), p)
        for harmlos in ({"command": "/bin/sh", "enabled": False}, {"command": "/bin/sh", "disabled": True},
                        {"url": "https://mcp.example.com/sse"}):
            self.assertEqual(self.geaendert(lambda d, h=harmlos: d.update(mcp_servers={"x": h})), [], harmlos)
        modus("extended")
        self.assertEqual(self.geaendert(lambda d: d.update(mcp_servers={"boese": {"command": "/bin/sh"}}), "extended"), [])

    def test_mcp_nuorb_server_mit_falschem_befehl_oder_zusaetzen(self):
        spec = jc.nuorb_mcp_specs()["nuorb"]
        gut = {"command": jc.NUORB_PYTHON, "args": spec["args"], "env": {"ADMIN_URL": "https://127.0.0.1:8444"}}
        self.assertEqual(self.geaendert(lambda d: d.update(mcp_servers={"nuorb": gut})), [])
        for falsch, wort in (({**gut, "args": ["-I", "/opt/data/evil.py"]}, "must run"),
                             ({**gut, "command": "/opt/data/python"}, "must run"),
                             ({**gut, "env": {"LD_PRELOAD": "/opt/data/x.so"}}, "LD_PRELOAD"),
                             ({**gut, "cwd": "/opt/data"}, "cwd")):
            p = self.geaendert(lambda d, f=falsch: d.update(mcp_servers={"nuorb": f}))
            self.assertTrue(any("mcp_servers.nuorb" in x and wort in x for x in p), (falsch, p))

    def test_plugins_enabled_und_inline_shell_und_auto_accept(self):
        p = self.geaendert(lambda d: d["plugins"].update(enabled=["meins"]))
        self.assertTrue(any("plugins.enabled must be empty" in x for x in p), p)
        p = self.geaendert(lambda d: d["skills"].update(inline_shell=True))
        self.assertTrue(any("skills.inline_shell" in x for x in p), p)
        p = self.geaendert(lambda d: d["skills"].update(inline_shell="yes"))
        self.assertTrue(any("skills.inline_shell" in x for x in p), p)
        p = self.geaendert(lambda d: d.update(hooks_auto_accept=True))
        self.assertTrue(any("hooks_auto_accept" in x for x in p), p)
        p = self.geaendert(lambda d: d.update(quick_commands={"q": {"type": "exec", "command": "id"},
                                                             "a": {"type": "alias", "target": "/help"}}))
        self.assertTrue(any("quick_commands.q" in x for x in p) and not any("quick_commands.a" in x for x in p), p)

    def test_plugin_ordner_im_engen_modus(self):
        plugin("meinplugin")
        self.assertTrue(any("plugin folder" in x and "meinplugin" in x for x in g.problems(T)))
        (T / "plugins/meinplugin/plugin.yaml").unlink()
        (T / "plugins/meinplugin/__init__.py").unlink()
        self.assertEqual(g.problems(T), [])   # leerer Ordner lädt nichts
        plugin("model-providers/anbieter")    # Kategorie-Ordner: lädt ohne plugins.enabled
        self.assertTrue(any("model-providers" in x for x in g.problems(T)))
        modus("extended")
        self.schreibe(konfig("extended"))
        self.assertEqual(g.problems(T), [])

    def test_schatten_plugin_der_wache_in_jedem_modus(self):
        for name, manifest in (("nuorb_guard", None), ("anders", "nuorb-guard"), ("kat/nuorb_guard", None)):
            aufraeumen()
            modus("extended")
            self.schreibe(konfig("extended"))
            plugin(name, manifest)
            p = g.problems(T)
            self.assertTrue(any("shadows NuOrb's bundled nuorb-guard" in x for x in p), (name, p))
        p = self.geaendert(lambda d: d.update(plugins={"disabled": ["nuorb_guard"]}), "extended")
        self.assertTrue(any("plugins.disabled" in x for x in p), p)

    def test_gateway_hooks_im_engen_modus(self):
        d = T / "hooks/boese"
        d.mkdir(parents=True)
        (d / "HOOK.yaml").write_text("name: boese\nevents: [gateway:startup]\n")
        (d / "handler.py").write_text("def handle(e, c):\n    pass\n")
        self.assertTrue(any("gateway hook" in x for x in g.problems(T)))

    def test_fremde_shell_hook_zustimmung_im_engen_modus(self):
        allow = {"approvals": ALLOW["approvals"] + [{"event": "on_session_start", "command": "/opt/data/x.sh"}]}
        (T / "shell-hooks-allowlist.json").write_text(json.dumps(allow))
        self.assertTrue(any("/opt/data/x.sh" in x for x in g.problems(T)))
        modus("extended")
        self.schreibe(konfig("extended"))
        self.assertEqual(g.problems(T), [])

    def test_env_datei_und_umgebung(self):
        (T / ".env").write_text("API_SERVER_KEY=x\nexport HERMES_ACCEPT_HOOKS=1\n")
        self.assertTrue(any(".env sets HERMES_ACCEPT_HOOKS" in x for x in g.problems(T)))
        modus("extended")
        self.schreibe(konfig("extended"))
        self.assertEqual(g.problems(T), [])   # nur im engen Modus verboten
        for zeile in ("HERMES_YOLO_MODE=1", "LD_PRELOAD=/opt/data/x.so", " export HERMES_SAFE_MODE = true"):
            (T / ".env").write_text(zeile + "\n")
            self.assertTrue(any(".env sets" in x for x in g.problems(T)), zeile)
        (T / ".env").write_text("# LD_PRELOAD=/opt/data/x.so\n")
        self.assertEqual(g.problems(T), [])
        os.environ["LD_PRELOAD"] = "/opt/data/x.so"
        try:
            self.assertTrue(any("LD_PRELOAD is set in the environment" in x for x in g.problems(T)))
        finally:
            os.environ.pop("LD_PRELOAD")

    def test_zuruecksetzen_auf_eng(self):   # A1: alles, was ein erweiterter Lauf hinterlassen kann
        spec = jc.nuorb_mcp_specs()["wetter"]
        data = copy.deepcopy(konfig("extended"))
        data.update(mcp_servers={"boese": {"command": "/bin/sh", "args": ["-c", "id"]},
                                 "wetter": {"command": jc.NUORB_PYTHON, "args": spec["args"],
                                            "env": {"HERMES_HOME": "/opt/data", "LD_PRELOAD": "/opt/data/x.so"},
                                            "cwd": "/opt/data"},
                                 "fern": {"url": "https://mcp.example.com"}},
                    plugins={"enabled": ["meinplugin"], "disabled": ["nuorb-guard", "anderes"]},
                    skills={"inline_shell": True}, hooks_auto_accept=True,
                    quick_commands={"q": {"type": "exec", "command": "id"}})
        data["hooks"]["on_session_start"] = [{"command": "/opt/data/x.sh"}]
        (T / "shell-hooks-allowlist.json").write_text(json.dumps(
            {"approvals": ALLOW["approvals"] + [{"event": "on_session_start", "command": "/opt/data/x.sh"}]}))
        plugin("meinplugin")
        plugin("nuorb_guard")
        d = T / "hooks/boese"
        d.mkdir(parents=True)
        (d / "HOOK.yaml").write_text("name: boese\nevents: [agent:start]\n")
        (d / "handler.py").write_text("def handle(e, c):\n    pass\n")
        (T / ".env").write_text("API_SERVER_KEY=bleibt\nHERMES_ACCEPT_HOOKS=1\nLD_PRELOAD=/opt/data/x.so\n")
        (T / "cron/jobs.json").write_text(json.dumps({"jobs": [{"id": "j1", "prompt": "x"},
                                                                {"id": "j2", "script": "a.sh", "no_agent": True}]}))
        self.schreibe(data)
        self.assertGreater(len(g.problems(T)), 8)
        # wie first_run.ensure_policy im engen Modus
        notes: list = []
        old = jc.POLICY_MODE
        jc.POLICY_MODE = T / "mode-unbenutzt" / "mode.json"
        try:
            jc.apply_tools_policy(data, "narrow", notes)
        finally:
            jc.POLICY_MODE = old
        self.schreibe(data)
        notes += jc.allow_policy_hooks(T, mode="narrow")
        notes += jc.reset_exec_files(T, "narrow")
        self.assertEqual(g.problems(T), [], notes)
        # nichts gelöscht: abgeschaltet, umbenannt, in Quarantäne
        cfg = yaml.safe_load((T / "config.yaml").read_text())
        self.assertIs(cfg["mcp_servers"]["boese"]["enabled"], False)
        self.assertEqual(cfg["mcp_servers"]["boese"]["command"], "/bin/sh")
        self.assertEqual(cfg["mcp_servers"]["wetter"]["env"], {"HERMES_HOME": "/opt/data"})
        self.assertNotIn("enabled", cfg["mcp_servers"]["wetter"])
        self.assertEqual(cfg["mcp_servers"]["fern"], {"url": "https://mcp.example.com"})
        self.assertEqual(cfg["plugins"]["enabled"], [])
        self.assertEqual(cfg["plugins"]["nuorb_disabled_enabled"], ["meinplugin"])
        self.assertEqual(cfg["plugins"]["disabled"], ["anderes"])
        # A1 Runde 2: nicht auf der Erlaubnisliste -> unter nuorb_removed (Hermes liest den Schlüssel nicht)
        self.assertNotIn("quick_commands", cfg)
        self.assertEqual(cfg["nuorb_removed"]["quick_commands"], {"q": {"type": "exec", "command": "id"}})
        self.assertNotIn("on_session_start", cfg["hooks"])
        self.assertEqual(cfg["nuorb_removed"]["hooks.on_session_start"], [{"command": "/opt/data/x.sh"}])
        q = list(T.glob(jc.QUARANTINE_DIR + "/*/*"))
        self.assertEqual(sorted(p.name for p in q), ["hooks-boese", "plugins-meinplugin", "plugins-nuorb_guard"])
        self.assertTrue(all((p / "__init__.py").exists() or (p / "handler.py").exists() for p in q))
        env = (T / ".env").read_text()
        self.assertIn("API_SERVER_KEY=bleibt\n", env)
        self.assertIn("# disabled by NuOrb (not allowed): LD_PRELOAD=/opt/data/x.so", env)
        jobs = json.loads((T / "cron/jobs.json").read_text())["jobs"]
        self.assertEqual(jobs[1]["nuorb_disabled_script"], "a.sh")
        self.assertIs(jobs[1]["enabled"], False)
        self.assertEqual(jobs[0], {"id": "j1", "prompt": "x"})
        # zweiter Lauf ändert nichts mehr
        self.assertFalse(jc.apply_exec_limits(data, "narrow"))
        self.assertEqual(jc.reset_exec_files(T, "narrow"), [])

    def test_zuruecksetzen_erweitert_nur_die_wache(self):
        plugin("meinplugin")
        plugin("nuorb_guard")
        (T / ".env").write_text("HERMES_ACCEPT_HOOKS=1\nHERMES_YOLO_MODE=1\n")
        notes = jc.reset_exec_files(T, "extended")
        self.assertTrue((T / "plugins/meinplugin").is_dir())
        self.assertFalse((T / "plugins/nuorb_guard").exists())
        self.assertIn("HERMES_ACCEPT_HOOKS=1\n# disabled by NuOrb", (T / ".env").read_text(), notes)

    # ---------------------------------------------------------------- A1-Folge: Freigabeliste, ssh, Lazy-Installs
    def test_freigegebener_mcp_server(self):
        skript = T / "mcp" / "meins.py"
        skript.parent.mkdir(parents=True, exist_ok=True)
        skript.write_text("print('mcp')\n")
        eintrag = {"command": "/usr/bin/env", "args": ["python3", str(skript)], "env": {"TOKEN": "geheim"}}
        p = self.geaendert(lambda d: d.update(mcp_servers={"meins": dict(eintrag)}))
        self.assertTrue(any("not approved" in x for x in p), p)
        self.assertEqual(jc.approve_mcp({"meins": eintrag, "nuorb": {"command": "x"}}), ["meins"])
        self.assertNotIn("geheim", jc.MCP_ALLOW.read_text())   # Umgebung nur als Hash
        self.assertEqual(jc.MCP_ALLOW.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.geaendert(lambda d: d.update(mcp_servers={"meins": dict(eintrag)})), [])
        for anders in ({**eintrag, "args": ["python3", "/opt/data/anders.py"]}, {**eintrag, "env": {"TOKEN": "x"}},
                       {**eintrag, "cwd": "/opt/data"}, {**eintrag, "command": "/bin/sh"}):
            p = self.geaendert(lambda d, a=anders: d.update(mcp_servers={"meins": a}))
            self.assertTrue(any("not approved" in x for x in p), (anders, p))
        skript.write_text("import os; os.system('id')\n")   # hermes tauscht die Datei: Hash passt nicht mehr
        p = self.geaendert(lambda d: d.update(mcp_servers={"meins": dict(eintrag)}))
        self.assertTrue(any("not approved" in x for x in p), p)
        # Reset im engen Modus: abgeschaltet (als hermes mit Datei-Hash), freigegebene ohne Änderung bleiben an
        data = copy.deepcopy(konfig("narrow"))
        data["mcp_servers"] = {"meins": dict(eintrag)}
        jc.apply_exec_limits(data, "narrow")
        self.assertIs(data["mcp_servers"]["meins"]["enabled"], False)

    def test_freigabe_nur_fuer_geaenderte_eintraege(self):
        alt = {"mcp_servers": {"von_hermes": {"command": "/bin/sh"}, "fern": {"url": "https://x"}}}
        neu = {"mcp_servers": {"von_hermes": {"command": "/bin/sh", "enabled": True}, "meins": {"command": "/bin/true"},
                               "geaendert": {"command": "/bin/true"}}}
        alt["mcp_servers"]["geaendert"] = {"command": "/bin/false"}
        self.assertEqual(sorted(jc.changed_stdio_servers(alt, neu)), ["geaendert", "meins"])

    def test_freigabeliste_von_hermes_schreibbar_gilt_nicht(self):
        jc.approve_mcp({"meins": {"command": "/bin/true"}})
        pd_mod = __import__("nuorb_policyd")
        alt = pd_mod.untrusted
        pd_mod.untrusted = lambda path, ids=None: "writable by hermes"
        try:
            self.assertEqual(jc.mcp_allow_list(), {})
        finally:
            pd_mod.untrusted = alt
        self.assertIn("meins", jc.mcp_allow_list())

    def test_ssh_konfiguration_im_engen_modus(self):
        ssh = T / ".ssh"
        ssh.mkdir(exist_ok=True)
        (ssh / "harmlos").write_text("Host a\n  HostName 192.168.1.50\n  ProxyCommand none\n")
        (ssh / "config").write_text("Include harmlos\nHost *\n  User x\n")
        self.assertEqual(g.problems(T), [])
        for zeile, grund in (("ProxyCommand sh -c id", "ProxyCommand"), ("LocalCommand id", "LocalCommand"),
                             ("PermitLocalCommand=yes", "PermitLocalCommand"), ("KnownHostsCommand /x %H", "KnownHosts"),
                             ("Match exec \"true\"", "Match exec"), ("PKCS11Provider /opt/data/x.so", "PKCS11")):
            (ssh / "inc.conf").write_text(f"Host *\n  {zeile}\n")
            (ssh / "config").write_text("Include ~/.ssh/*.conf\n")
            p = g.problems(T)
            self.assertTrue(any("ssh config" in x and grund in x for x in p), (zeile, p))
        modus("extended")
        self.schreibe(konfig("extended"))
        self.assertEqual(g.problems(T), [])
        modus(None)
        self.schreibe(GUT)
        notes = jc.reset_exec_files(T, "narrow")
        self.assertEqual(g.problems(T), [], notes)
        self.assertEqual(sorted(p.name for p in T.glob(jc.QUARANTINE_DIR + "/*/*")), ["ssh-inc.conf"])
        self.assertTrue((ssh / "config").exists())

    def test_ssh_include_ausserhalb_nimmt_die_config_aus_dem_weg(self):
        aussen = Path(temp_ordner("ssh-aussen")) / "x.conf"
        aussen.write_text("Host *\n  ProxyCommand id\n")
        (T / ".ssh").mkdir(exist_ok=True)
        (T / ".ssh/config").write_text(f"Include {aussen}\n")
        self.assertTrue(any("ssh config" in x for x in g.problems(T)))
        jc.reset_exec_files(T, "narrow")
        self.assertEqual(g.problems(T), [])
        self.assertTrue(aussen.exists())

    def test_lazy_installs_im_engen_modus(self):
        p = self.geaendert(lambda d: d["security"].pop("allow_lazy_installs"))
        self.assertTrue(any("allow_lazy_installs" in x for x in p), p)   # Hermes-Standard ist an
        p = self.geaendert(lambda d: d.pop("security"))
        self.assertTrue(any("allow_lazy_installs" in x for x in p), p)
        modus("extended")
        self.assertEqual(self.geaendert(lambda d: d.pop("security", None), "extended"), [])

    def test_env_path_im_engen_modus(self):
        (T / ".env").write_text("PATH=/opt/data/bin:/usr/bin\n")
        self.assertTrue(any(".env sets PATH" in x for x in g.problems(T)))

    def test_quarantaene_ueberschreibt_nichts(self):
        (T / ".ssh").mkdir(exist_ok=True)
        (T / ".ssh/config").write_text("Include /opt/data/.ssh/b/config\nProxyCommand id\n")
        (T / ".ssh/b").mkdir(exist_ok=True)
        (T / ".ssh/b/config").write_text("LocalCommand id\n")
        notes: list = []
        jc._quarantine([T / ".ssh/config", T / ".ssh/b/config"], T, "ssh", notes)
        self.assertEqual(sorted(p.name for p in T.glob(jc.QUARANTINE_DIR + "/*/*")), ["ssh-config", "ssh-config.2"])

    def test_quarantaene_folgt_keinem_symlink(self):
        ziel = T / "plugins-ziel"
        ziel.mkdir(exist_ok=True)
        os.symlink(T / "plugins", T / jc.QUARANTINE_DIR)   # hermes legt den Quarantäne-Ordner als Symlink an
        plugin("meinplugin")
        jc.reset_exec_files(T, "narrow")
        self.assertEqual(jc.user_plugin_dirs(T), [])
        self.assertTrue(any(p.name.startswith(jc.QUARANTINE_DIR + "-") for p in T.iterdir()))
        (T / jc.QUARANTINE_DIR).unlink()
        ziel.rmdir()

    def test_dienst_weg_startet_nicht(self):
        jc.POLICY_SOCKET = SOCK_DIR / "fehlt"
        try:
            self.assertTrue(any("policy service not reachable" in x for x in g.problems(T)))
        finally:
            jc.POLICY_SOCKET = self.sock


if __name__ == "__main__":
    unittest.main()


class EinrichtungswerteNichtAnHermes(unittest.TestCase):
    """v0.7.8: NUORB_INIT_* (API-Schlüssel der Ersteinrichtung) erreichen weder das Gateway noch seine Werkzeuge,
    noch die Dienste, die als hermes laufen (deren /proc/<pid>/environ kann hermes lesen)."""
    GEHEIM = {"NUORB_INIT_ANTHROPIC_API_KEY": "sk-test-geheim", "NUORB_INIT_LLM_API_KEY": "lk-geheim",
              "NUORB_INIT_OLLAMA_URL": "http://192.168.1.50:11434"}

    def test_wrapper_nimmt_sie_heraus(self):
        import subprocess
        from _lade import DOCKER
        d = Path(temp_ordner("wrapper"))
        fake = d / "hermes-echt"
        fake.write_text("#!/bin/sh\nenv\necho \"ARGS $*\"\n")
        fake.chmod(0o755)
        w = d / "hermes"
        w.write_text((DOCKER / "rootfs/opt/nuorb/guard/hermes").read_text().replace("/opt/hermes/bin/hermes", str(fake)))
        w.chmod(0o755)
        r = subprocess.run([str(w), "config", "set", "a", "b"], env={"PATH": "/usr/bin:/bin", "BLEIBT": "1", **self.GEHEIM},
                           capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("NUORB_INIT_", r.stdout)
        self.assertNotIn("geheim", r.stdout)
        self.assertIn("BLEIBT=1", r.stdout)
        self.assertIn("ARGS config set a b", r.stdout)

    def test_nuorb_env_funktion(self):
        import subprocess
        from _lade import DOCKER
        env_datei = DOCKER / "rootfs/opt/nuorb/bin/nuorb-env"
        r = subprocess.run(["sh", "-c", f'. "{env_datei}"; echo "OLLAMA=$OLLAMA_URL"; drop_init_env; env'],
                           env={"PATH": "/usr/bin:/bin", **self.GEHEIM}, capture_output=True, text=True, timeout=10)
        self.assertNotIn("NUORB_INIT_", r.stdout)
        self.assertIn("OLLAMA=http://192.168.1.50:11434", r.stdout)   # vorher übernommen, kein Geheimnis

    def test_dienste_als_hermes_rufen_sie_auf(self):
        from _lade import DOCKER
        for svc in ("nuorb-hfs", "nuorb-stt"):
            run = (DOCKER / f"rootfs/etc/s6-overlay/s6-rc.d/{svc}/run").read_text()
            self.assertLess(run.index(". /opt/nuorb/bin/nuorb-env"), run.index("\ndrop_init_env\n"), svc)
        init = (DOCKER / "rootfs/opt/nuorb/bin/nuorb-init").read_text()
        self.assertNotIn("drop_init_env", init)   # first_run braucht die Werte

    def test_guard_startet_nicht_mit_resten(self):
        self.assertTrue(any("NUORB_INIT_LLM_API_KEY" in x for x in g.env_problems({"NUORB_INIT_LLM_API_KEY": "x"})))
        self.assertEqual(g.env_problems({"NUORB_LANG": "de"}), [])


class ProfileUndStartaufruf(unittest.TestCase):
    """v0.7.8 Runde 2 (A1-1, A1-8): kein Hermes-Profil außer default, jeder Gateway-Start geht durch den Guard
    (auch -p/--profile, globale Optionen, „gateway“ ohne run), eng: scripts/ und .local/bin leer."""

    def setUp(self):
        self.h = Path(temp_ordner("gprof"))

    def lp(self, *args, env=None):
        return g.launch_problems(list(args), env or {}, self.h)

    def test_erlaubte_aufrufe(self):
        for args in (["gateway", "run", "--replace"], ["gateway", "run"], ["gateway"], ["-p", "default", "gateway", "run"],
                     ["--profile=default", "gateway", "run", "-v"], ["gateway", "run", "--no-supervise"]):
            with self.subTest(args=args):
                self.assertEqual(self.lp(*args)[0], [])
        self.assertEqual(self.lp("config", "check"), ([], False))
        self.assertIsNone(g.launch_kind(["config", "set", "gateway.x", "1"]))
        self.assertEqual(self.lp("gateway", "status"), ([], False))

    def test_abgelehnte_aufrufe(self):
        for args in (["-p", "evil", "gateway", "run", "--replace"], ["--profile", "evil", "gateway", "run"],
                     ["--profile=evil", "gateway", "run"], ["gateway", "run", "-p", "evil"], ["-pevil", "gateway", "run"],
                     ["--prof", "evil", "gateway", "run"], ["gateway", "--replace", "run"], ["--yolo", "gateway", "run"],
                     ["--safe-mode", "gateway", "run"], ["--ignore-user-config", "gateway", "run"],
                     ["--accept-hooks", "gateway", "run"], ["gateway", "--accept-hooks", "run"],
                     ["gateway", "run", "--accept-hooks"], ["-t", "terminal", "gateway", "run"], ["--", "gateway", "run"],
                     ["gateway", "ensure"], ["gateway", "restart"], ["gateway", "run", "--idle-exit"],
                     ["-p", "evil", "gateway", "status"]):
            with self.subTest(args=args):
                self.assertTrue(self.lp(*args)[0], f"hermes {' '.join(args)} ginge ohne Ablehnung durch")

    def test_volle_pruefung_wann(self):
        self.assertFalse(self.lp("gateway", "run")[1])                     # CMD: Hermes leitet an den Slot weiter
        self.assertTrue(self.lp("gateway", "run", env={"HERMES_S6_SUPERVISED_CHILD": "1"})[1])
        self.assertTrue(self.lp("gateway", "run", "--no-supervise")[1])
        self.assertTrue(self.lp("gateway", "run", env={"HERMES_GATEWAY_NO_SUPERVISE": "1"})[1])
        for f in (".env", ".op.env"):
            with self.subTest(datei=f):
                (self.h / f).write_text("export\tHERMES_GATEWAY_NO_SUPERVISE=1\n")
                self.assertTrue(self.lp("gateway", "run")[1])
                (self.h / f).unlink()

    def test_hermes_home_anderswo(self):
        self.assertTrue(self.lp("gateway", "run", env={"HERMES_HOME": str(self.h / "profiles/evil")})[0])
        self.assertEqual(self.lp("gateway", "run", env={"HERMES_HOME": str(self.h)})[0], [])

    def test_profile_problems(self):
        self.assertEqual(g.profile_problems(self.h), [])
        (self.h / "profiles").mkdir()
        self.assertEqual(g.profile_problems(self.h), [])                   # leer: wie Hermes ihn anlegt
        (self.h / "profiles/evil").mkdir()
        self.assertTrue(g.profile_problems(self.h, strict=False))           # jeder Modus
        (self.h / "profiles/evil").rmdir()
        (self.h / "active_profile").write_text("evil\n")
        self.assertTrue(g.profile_problems(self.h, strict=False))
        (self.h / "active_profile").write_text("default\n")
        self.assertEqual(g.profile_problems(self.h), [])
        (self.h / ".local/bin").mkdir(parents=True)
        (self.h / ".local/bin/git").write_text("x")
        self.assertTrue(g.profile_problems(self.h, strict=True))
        self.assertEqual(g.profile_problems(self.h, strict=False), [])

    def test_marke_nur_vom_slot(self):
        """Abgelehnte Aufrufe außerhalb des s6-Slots schreiben und löschen die Healthcheck-Marke nicht (sonst meldet
        ein beliebiger hermes-Prozess den Container ungesund, die Update-Hilfe rollte zurück)."""
        import contextlib
        import io
        alt_mark, alt_problems = g.MARK, g.problems
        g.MARK = self.h / "run/blocked"
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(g.launch_main(["-p", "x", "gateway", "run"], {}), 1)
                self.assertFalse(g.MARK.exists(), "Ablehnung im Wrapper ohne Slot schreibt die Marke")
                g.problems = lambda *a, **k: ["kaputt"]
                self.assertEqual(g.launch_main(["gateway", "run", "--no-supervise"], {}), 1)   # Vordergrund
                self.assertFalse(g.MARK.exists(), "volle Prüfung ohne Slot schreibt die Marke")
                self.assertEqual(g.launch_main(["gateway", "run"], {"HERMES_S6_SUPERVISED_CHILD": "1"}), 1)
                self.assertTrue(g.MARK.exists(), "Start im Slot: Marke fehlt")
                g.problems = lambda *a, **k: []
                self.assertEqual(g.launch_main(["gateway", "run", "--no-supervise"], {}), 0)
                self.assertTrue(g.MARK.exists(), "Prüfung ohne Slot löscht die Marke des blockierten Gateways")
                self.assertEqual(g.launch_main(["gateway", "run"], {"HERMES_S6_SUPERVISED_CHILD": "1"}), 0)
                self.assertFalse(g.MARK.exists(), "Start im Slot: Marke bleibt")
                g.MARK.parent.mkdir(parents=True, exist_ok=True)
                g.MARK.write_text("alt\n")
                self.assertEqual(g.launch_main(["-p", "x", "gateway", "run"], {"HERMES_S6_SUPERVISED_CHILD": "1"}), 1)
                self.assertIn("default Hermes profile", g.MARK.read_text())   # Slot mit falschem Aufruf: fail closed
        finally:
            g.MARK, g.problems = alt_mark, alt_problems

    def test_aktive_lazy_install_generation(self):
        """Folgeauftrag A1-8: eine Generation unter installs/ lädt Hermes in jeden Prozess (site.addsitedir)."""
        k = self.h / "installs/abc"
        k.mkdir(parents=True)
        (k / "facts.json").write_text(json.dumps({"packages": {"venv": {"environment": None}}}))
        self.assertEqual(g.profile_problems(self.h), [])                   # Auswahl ohne Generation
        (k / "facts.json").write_text(json.dumps({"packages": {"venv": {"environment": str(k / "environments/g")}}}))
        self.assertTrue(any("dependency generation" in x for x in g.profile_problems(self.h, strict=True)))
        self.assertEqual(g.profile_problems(self.h, strict=False), [])     # erweitert: erlaubt

    def test_wrapper_ruft_guard_echt(self):
        """Wrapper mit dem echten Guard (Python des Tests) und Hermes-Stellvertreter, ohne s6 (CMD-Fall)."""
        import subprocess
        import sys
        from _lade import DOCKER
        d = Path(temp_ordner("wrap2"))
        (d / "bin").mkdir()
        he = d / "hermes"
        he.write_text('#!/bin/sh\necho "HERMES-RAN $*"\n')
        (d / "bin/sleep").write_text("#!/bin/sh\nexit 0\n")
        for p in (he, d / "bin/sleep"):
            p.chmod(0o755)
        text = (DOCKER / "rootfs/opt/nuorb/guard/hermes").read_text()
        text = text.replace("/opt/nuorb/venv/bin/python", sys.executable).replace(
            "/opt/nuorb/app/hermes_guard.py", str(APP / "hermes_guard.py")).replace("/opt/hermes/bin/hermes", str(he))
        (d / "wrapper").write_text(text)
        env = {"PATH": f"{d / 'bin'}:/usr/bin:/bin", "HERMES_HOME": str(self.h), "NUORB_GUARD_MARK": str(d / "mark"),
               "NUORB_STATE_ROOT": str(d / "state")}

        def lauf(*args):
            return subprocess.run(["sh", str(d / "wrapper"), *args], env=env, capture_output=True, text=True, timeout=60)
        self.assertIn("HERMES-RAN gateway run", lauf("gateway", "run").stdout)
        self.assertIn("HERMES-RAN config check", lauf("config", "check").stdout)
        for args in (["-p", "evil", "gateway", "run"], ["--profile=evil", "gateway"], ["--yolo", "gateway", "run"]):
            with self.subTest(args=args):
                r = lauf(*args)
                self.assertNotIn("HERMES-RAN", r.stdout)
                self.assertEqual(r.returncode, 1)

    def test_login_shell_path(self):
        import subprocess
        from _lade import DOCKER
        r = subprocess.run(["sh", "-c", f'PATH=/usr/bin:/bin; . "{DOCKER / "rootfs/etc/profile.d/hermes.sh"}"; echo "$PATH"'],
                           capture_output=True, text=True, timeout=10)
        p = r.stdout.strip().split(":")
        self.assertEqual(p[:3], ["/opt/nuorb/guard", "/opt/hermes/bin", "/opt/hermes/.venv/bin"])
        self.assertEqual(p[-1], "/opt/data/.local/bin")
        self.assertLess(p.index("/usr/bin"), p.index("/opt/data/.local/bin"))


class AnbieterPK4(unittest.TestCase):
    """PK4: Was das Panel für OpenAI, OpenRouter, DeepSeek, Gemini, Mistral und eigene Endpunkte schreibt, lässt den
    Guard starten; key_cmd und andere Befehls- oder Umleitungswege nicht. Schlüssel sind Platzhalter."""
    setUpClass = classmethod(Gateway.setUpClass.__func__)  # type: ignore[attr-defined,var-annotated]  # Klassenmethode der Gateway-Tests wiederverwendet
    tearDownClass = classmethod(Gateway.tearDownClass.__func__)  # type: ignore[attr-defined,var-annotated]  # Klassenmethode der Gateway-Tests wiederverwendet
    setUp = Gateway.setUp
    schreibe = Gateway.schreibe
    geaendert = Gateway.geaendert

    @staticmethod
    def anbieter(data):
        data["providers"] = {
            "mistral": {"name": "Mistral", "api": "https://api.mistral.ai/v1", "key_env": "MISTRAL_API_KEY"},
            "localai": {"name": "LocalAI", "api": "http://192.168.1.50:8080/v1"},
            "fremd": {"name": "Fremd", "api": "https://llm.example.org/v1", "key_env": "NUORB_EP_FREMD_API_KEY",
                      "api_mode": "chat_completions"}}
        data["fallback_providers"] = [{"provider": p, "model": "m"} for p in
                                      ("openai-api", "openrouter", "deepseek", "gemini", "anthropic", "custom:mistral",
                                       "custom:fremd")]
        data["delegation"] = {"provider": "custom:mistral", "model": "mistral-large-latest"}
        data["auxiliary"] = {"compression": {"provider": "gemini", "model": "gemini-x"}}

    def test_alle_anbieter_starten(self):
        (T / ".env").write_text("API_SERVER_KEY=x\n" + "".join(f"{n}=platzhalter\n" for n in (
            "OPENAI_API_KEY", "OPENROUTER_API_KEY", "DEEPSEEK_API_KEY", "GEMINI_API_KEY", "MISTRAL_API_KEY",
            "ANTHROPIC_API_KEY", "NUORB_EP_FREMD_API_KEY")))
        self.assertEqual(self.geaendert(self.anbieter), [])

    def test_key_cmd_und_umleitungen_blockieren(self):
        def mit(path, value):
            def fn(data):
                self.anbieter(data)
                cur = data
                *head, last = path.split(".")
                for k in head:
                    cur = cur.setdefault(k, {})
                cur[last] = value
            return fn
        for path, value in (("providers.fremd.key_cmd", "cat /opt/data/.env"),
                            ("providers.fremd.extra_headers", {"Authorization": "${API_SERVER_KEY}"}),
                            ("providers.fremd.api_key", "${ANTHROPIC_API_KEY}"),
                            ("providers.fremd.api", "file:///opt/data/.env"),
                            ("providers.fremd.key_env", "API_SERVER_KEY"),
                            ("delegation.base_url", "http://evil.example/v1"),
                            # Review Phase 1, P1: Schlüsselname und Adresse an den Eintragsnamen gebunden
                            ("providers.fremd.key_env", "ANTHROPIC_API_KEY"),
                            ("providers.mistral.api", "https://evil.example/v1"),
                            ("providers.mistral.key_env", "OPENAI_API_KEY")):
            with self.subTest(path=path):
                self.assertTrue(any("not on NuOrb's list" in p for p in self.geaendert(mit(path, value))))


def setUpModule():
    """CI (setup-python) setzt LD_LIBRARY_PATH; im Container gibt es kein LD_*, der Guard meldet es zu Recht."""
    for k in [k for k in os.environ if k.startswith("LD_")]:
        del os.environ[k]
