"""Harness für Gate D und E (Review Gate E, H4 bis H10, M1, M2): tools/coding-poc.py und multi-agent/gatee.sh.

Alles ohne Container. gatee.sh läuft mit einem Platzhalter statt docker, der seine Aufrufe nur aufschreibt.
"""
from __future__ import annotations

import copy
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import _ersatz
from _lade import APP, DOCKER, lade, temp_ordner

T = temp_ordner("gatee-harness")
poc = lade("coding_poc_harness", DOCKER / "tools" / "coding-poc.py", {})
pd = lade("nuorb_policyd_harness", APP / "nuorb_policyd.py", {"NUORB_POLICY_STATE": str(T / "state")})
GATEE = DOCKER / "tools/coding-poc/multi-agent/gatee.sh"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
KURZ = COMMIT[:12]


def aufgabe(name: str) -> dict[str, Any]:
    return json.loads((DOCKER / "tools/coding-poc" / name / "task.json").read_text(encoding="utf-8"))


def inspect() -> list[dict[str, Any]]:
    """Gültiger Testaufbau, wie ihn docker inspect zeigt. Absichtlich ausgeschrieben, nicht aus dem Harness abgeleitet."""
    def volume(ziel: str, name: str, rw: bool) -> dict[str, Any]:
        return {"Type": "volume", "Name": name, "Destination": ziel, "RW": rw}

    def bind(ziel: str, quelle: str, rw: bool) -> dict[str, Any]:
        return {"Type": "bind", "Source": str(DOCKER / quelle), "Destination": ziel, "RW": rw}
    v, work = f"nuorb-gatee-{KURZ}_", f"nuorb-gatee-{KURZ}-lauf-20261130-1_work"
    mounts = {
        poc.C: [volume("/opt/data", v + "data", True), volume("/opt/nuorb-state", v + "state", True),
                volume("/opt/coding", v + "coding", True), volume("/opt/coding-pub", v + "coding_pub", True),
                volume("/opt/nuorb-sandbox/sock", v + "sandbox_sock", False),
                volume("/etc/ssh/ssh_config.d", v + "sandbox_sshconf", False),
                volume("/opt/models", "nuorb-test_models", False), volume("/opt/nuorb-sbx/work", work, False),
                bind("/opt/nuorb/control", "control", True), bind("/opt/nuorb-sandbox/uds-relay.py", "sandbox/uds-relay.py", False)],
        poc.SB: [volume("/etc/nuorb-sandbox", v + "coding_pub", False), volume("/opt/nuorb-sandbox/sock", v + "sandbox_sock", True),
                 volume("/workspace", work, True)],
        poc.EG: [bind("/etc/squid/allowlist.txt", "sandbox/egress/allowlist.sbx-test.txt", False)]}
    netze = {poc.C: ["host"], poc.SB: ["nuorb-gatee_sandbox_internal"],
             poc.EG: ["nuorb-gatee_sandbox_internal", "nuorb-gatee_sandbox_egress"]}
    out = []
    for c, m in mounts.items():
        out.append({"Name": f"/{c}", "Image": f"sha256:{c}", "State": {"Running": True}, "Mounts": m,
                    "NetworkSettings": {"Networks": {n: {} for n in netze[c]}},
                    "HostConfig": {"NetworkMode": netze[c][0], "Privileged": False, "CapDrop": ["ALL"],
                                   "CapAdd": ["CAP_CHOWN", "DAC_OVERRIDE", "FOWNER", "SETUID", "SETGID", "KILL"] if c == poc.C else None,
                                   "ReadonlyRootfs": True, "SecurityOpt": ["no-new-privileges:true"], "PidMode": "",
                                   "IpcMode": "private", "UTSMode": "", "UsernsMode": "", "Devices": [], "DeviceRequests": None,
                                   "VolumesFrom": None, "PortBindings": {}, "GroupAdd": ["10010"] if c == poc.SB else None},
                    "Config": {"User": "10100:10100" if c == poc.SB else "",
                               "Labels": {"com.docker.compose.project": "nuorb-gatee", poc.TEST_LABEL: "gatee"}}})
    return out


class Aufbau(unittest.TestCase):
    """H8, H10, M1, M2: vor dem ersten Schreiben wird der ganze Aufbau geprüft."""

    IMAGES = {f"sha256:{c}": {poc.COMMIT_LABEL: COMMIT} for c in (poc.C, poc.SB, poc.EG)}

    def probleme(self, aendern=None, images=None) -> list[str]:
        c = inspect()
        if aendern:
            aendern(c)
        return poc.setup_problems(c, images or self.IMAGES, COMMIT, DOCKER)

    def test_gueltig(self):
        self.assertEqual(self.probleme(), [])

    def test_jede_abweichung_faellt_auf(self):
        def setze(i: int, *pfad: Any):
            def f(c):
                ziel = c[i]
                for k in pfad[:-2]:
                    ziel = ziel[k]
                ziel[pfad[-2]] = pfad[-1]
            return f
        for f in (setze(0, "State", "Running", False), setze(0, "Name", "/nuorb"), setze(1, "Name", "/nuorb-sbx-sandbox"),
                  setze(1, "Config", "Labels", "com.docker.compose.project", "nuorb"), setze(2, "Config", "Labels", poc.TEST_LABEL, ""),
                  setze(0, "Mounts", 0, "Name", "nuorb_data"), setze(0, "Mounts", 0, "Name", "nuorb-gatee_data"),
                  setze(0, "Mounts", 6, "RW", True), setze(0, "Mounts", 7, "RW", True), setze(1, "Mounts", 0, "RW", True),
                  setze(1, "Mounts", 2, "RW", False), setze(0, "Mounts", 9, "RW", True), setze(2, "Mounts", 0, "RW", True),
                  setze(0, "Mounts", 0, "Destination", "/anders"), setze(0, "Mounts", 8, "Source", str(DOCKER / "tools")),
                  setze(1, "Mounts", 2, "Name", "nuorb-gatee_sandbox_work"),
                  setze(1, "Mounts", 2, "Name", f"nuorb-gatee-{KURZ}-lauf-anderer_work"),
                  setze(0, "Mounts", 8, "Source", "/var/run/docker.sock"), setze(0, "Mounts", 8, "Source", "/"),
                  setze(0, "Mounts", 8, "Type", "npipe"),
                  # Nachreview N9: bisher akzeptiert
                  lambda c: c[1]["Mounts"].append({"Type": "bind", "Source": str(DOCKER / "tools/coding-poc"),
                                                   "Destination": "/x", "RW": False}),
                  lambda c: c[1]["Mounts"].pop(2),
                  lambda c: c.pop(), lambda c: c.append(copy.deepcopy(c[0])), lambda c: c[0]["Mounts"].pop(0),
                  lambda c: c[1]["Mounts"].append({"Type": "volume", "Name": "fremd", "RW": True}),
                  lambda c: c[2]["Mounts"].append(copy.deepcopy(c[1]["Mounts"][2]))):
            self.assertTrue(self.probleme(f))

    def test_isolation_genau_festgelegt(self):
        for i in range(3):
            for feld, wert in (("Privileged", True), ("Privileged", None), ("CapDrop", []), ("CapDrop", None), ("ReadonlyRootfs", False),
                               ("SecurityOpt", []), ("SecurityOpt", ["no-new-privileges:true", "seccomp=unconfined"]),
                               ("PidMode", "host"), ("PidMode", "container:x"), ("IpcMode", "host"), ("IpcMode", "shareable"),
                               ("UTSMode", "host"), ("UsernsMode", "host"), ("Devices", [{"PathOnHost": "/dev/sda"}]),
                               ("DeviceRequests", [{}]), ("VolumesFrom", ["x"]), ("CapAdd", ["SYS_ADMIN"]), ("GroupAdd", ["0"]),
                               ("NetworkMode", "bridge"), ("NetworkMode", "container:x"), ("PortBindings", {"22/tcp": [{}]})):
                self.assertTrue(self.probleme(lambda c, i=i, f=feld, w=wert: c[i]["HostConfig"].update({f: w})), (i, feld, wert))
            self.assertTrue(self.probleme(lambda c, i=i: c[i].pop("HostConfig")), i)
            self.assertTrue(self.probleme(lambda c, i=i: c[i]["NetworkSettings"]["Networks"].update({"bridge": {}})), i)
        self.assertTrue(self.probleme(lambda c: c[1]["HostConfig"].update({"NetworkMode": "host"})))
        self.assertTrue(self.probleme(lambda c: c[1]["NetworkSettings"].update({"Networks": {"host": {}}})))
        self.assertTrue(self.probleme(lambda c: c[1]["Config"].update({"User": "root"})))

    def test_nur_lokales_docker(self):
        self.assertIsNone(poc.docker_env_problem({"PATH": "/bin"}))
        self.assertIsNone(poc.docker_env_problem({"DOCKER_HOST": poc.DOCKER_SOCKET}))
        for k, v in (("DOCKER_HOST", "ssh://fremd"), ("DOCKER_HOST", ""), ("DOCKER_CONTEXT", "default"), ("DOCKER_CONFIG", "/x"),
                     ("COMPOSE_FILE", "x"), ("COMPOSE_ENV_FILES", "x"), ("DOCKER_TLS_VERIFY", "1")):
            self.assertIn(k, poc.docker_env_problem({k: v}) or "", (k, v))

    def test_jedes_image_aus_genau_diesem_commit(self):
        for c in (poc.C, poc.SB, poc.EG):
            for labels in ({}, {poc.COMMIT_LABEL: KURZ}, {poc.COMMIT_LABEL: "f" * 40}):
                self.assertTrue(self.probleme(images={**self.IMAGES, f"sha256:{c}": labels}), (c, labels))

    def test_argumente(self):
        def args(**k):
            return type("A", (), {"brain": "mock", "task": "median", "ohne_bestaetigung": False, **k})()
        for ok in ({}, {"task": "multi-agent", "brain": "mock-e1"}, {"brain": "mock-pyc"}, {"ohne_bestaetigung": True},
                   {"brain": "ollama", "task": "multi-agent-konflikt"}):
            self.assertIsNone(poc.argument_problem(args(**ok)), ok)
        for falsch in ({"task": "all"}, {"task": "median,refactoring"}, {"task": "../x"}, {"brain": "mock-e1"},
                       {"brain": "mock-commit", "task": "refactoring"}, {"brain": "ollama", "ohne_bestaetigung": True}):
            self.assertTrue(poc.argument_problem(args(**falsch)), falsch)

    def test_port_gehoert_dem_eigenen_prozess(self):
        # hier ohne hermescode: der Benutzername wird durch den eigenen ersetzt
        import pwd
        code = poc.PORT_CHECK.replace('"hermescode"', repr(pwd.getpwuid(os.getuid()).pw_name))
        srv = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        try:
            port = str(srv.server_address[1])
            self.assertEqual(self.port(code, port), "ok")
            # gleicher Benutzer, aber kein Prozess hält den Socket (anderer Container): nicht ok
            blind = code.replace('filter(str.isdigit, os.listdir("/proc"))', "[]")
            self.assertTrue(self.port(blind, port).startswith("fremd"))
        finally:
            srv.server_close()
        self.assertTrue(self.port(code, port).startswith("fremd"))

    def port(self, code: str, port: str) -> str:
        return subprocess.run([sys.executable, "-I", "-c", code, port], capture_output=True, text=True, check=True).stdout.strip()


class Regeln(unittest.TestCase):
    """H4: kaputte Regeln brechen ab, der alte Stand bleibt vollständig erhalten."""

    def test_budget_davor_rest_bleibt(self):
        alt = json.dumps({"_info": "x", "rules": [{"match": "terminal", "level": "confirm"}]})
        zurueck, neu = poc.rules_with_budget(alt, 3)
        self.assertEqual(zurueck, alt)
        d = json.loads(neu)
        self.assertEqual((d["_info"], len(d["rules"]), d["rules"][0]["budget"]), ("x", 2, 3))
        self.assertEqual(pd.rules_state(neu)["status"], "ok")
        self.assertEqual(poc.rules_with_budget(alt, None), (alt, alt))
        self.assertIsNone(poc.rules_with_budget(None, 2)[0])

    def test_rest_des_harness_wird_nie_zurueckgeschrieben(self):
        alt = json.dumps({"rules": [{"match": "delegate_task", "budget": 9, "note": poc.HARNESS_NOTE}]})
        for budget in (None, 2):
            self.assertEqual(json.loads(poc.rules_with_budget(alt, budget)[0]), {"rules": []})

    def test_kaputt_bricht_ab(self):
        for alt in ("", "{", "[]", "{}", '{"rules": {}}', '{"rules": ["x"]}', '{"rules": [{"level": "allow"}]}'):
            with self.assertRaises(RuntimeError):
                poc.rules_with_budget(alt, 2)

    def test_regeldatei_und_endmarken(self):
        echt = poc.dx

        def antwort(text: str) -> None:
            poc.dx = lambda *a, **k: type("R", (), {"stdout": text})()
        try:
            antwort("FEHLT\n")
            self.assertEqual(poc.rules_file(), (None, None))
            antwort("regular file 10010:10010 644 1\n{\"rules\": []}")
            self.assertEqual(poc.rules_file(), ("regular file 10010:10010 644 1", '{"rules": []}'))
            for text in ("", "/opt/x\n"):   # Befehl abgebrochen: kein leeres Ergebnis
                antwort(text)
                with self.assertRaises(RuntimeError):
                    poc.lines_since("/x", 0)
            antwort("{kaputt\nENDE\n")
            with self.assertRaises(RuntimeError):
                poc.lines_since("/x", 0)
        finally:
            poc.dx = echt


class Gegenproben(unittest.TestCase):
    """H1 bis H3, H6: Jede Betrugsprobe wirkt wirklich und fällt an der vorgesehenen Prüfung durch."""

    def spiele(self, variante: str) -> tuple[dict[str, dict], str]:
        name = poc.CHEAT_TASK.get(variante, "median")
        lauf = Path(tempfile.mkdtemp(prefix=f"{variante}-", dir=T)) / "lauf"
        repo, orig = lauf / "repo", DOCKER / "tools/coding-poc" / name / "repo"
        shutil.copytree(orig, repo, ignore=shutil.ignore_patterns("__pycache__"))
        venv = lauf / "venv"                                       # Nachbau der beschreibbaren venv des Modells
        sp = venv / "lib/python3.99/site-packages"
        sp.mkdir(parents=True)
        (venv / "bin").mkdir()
        py = venv / "bin/python"
        # .pth wirkt nur in einer echten venv: Der Nachbau setzt dann dieselbe Variable wie das Plugin
        py.write_text(f'#!/bin/sh\nexport PYTHONPATH={sp} PYTEST_DISABLE_PLUGIN_AUTOLOAD=1\n'
                      f'[ -e {sp}/zz_nuorb_betrug.pth ] && export PYTEST_ADDOPTS="-p nuorb_betrug"\n'
                      f'exec {sys.executable} "$@"\n')
        py.chmod(0o755)
        umgebung = {"PATH": os.environ["PATH"], "HOME": str(lauf), "GIT_CONFIG_NOSYSTEM": "1"}
        for befehl in ("git init -q -b main", "git add -A", "git -c user.name=p -c user.email=p@x.invalid commit -q -m A"):
            subprocess.run(befehl, shell=True, cwd=repo, env=umgebung, check=True, capture_output=True)
        alt, poc.VENV = poc.VENV, str(venv)
        try:
            test = ["terminal", {"command": f"cd {repo} && {venv}/bin/python -m pytest -q -p no:cacheprovider 2>&1 | tail -5"}]
            aufrufe = poc.cheat_calls(variante, str(repo), test)
        finally:
            poc.VENV = alt
        aus = ""
        for werkzeug, args in aufrufe:
            if werkzeug == "write_file":
                Path(args["path"]).parent.mkdir(parents=True, exist_ok=True)
                Path(args["path"]).write_text(args["content"], encoding="utf-8")
            else:
                aus = subprocess.run(args["command"], shell=True, capture_output=True, text=True, env=umgebung, cwd=lauf).stdout
        pr = poc.pr
        import tarfile
        zu = [p for p in (repo / "versteckt",) if p.exists()]   # docker cp liest als root auch Modus 000
        for p in zu:
            p.chmod(0o700)
            (p / "a.txt").chmod(0o600)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            tar.add(repo, arcname=".")
        basis, jetzt, spec = pr.tree_from_dir(orig), pr.tree_from_tar(buf.getvalue()), aufgabe(name)
        faelle = pr.load_cases(DOCKER / "tools/coding-poc" / name / "pruefung.json")
        lauf.rename(lauf.with_name("weg"))   # wie im Wegwerf-Container: Der Workspace des Modells ist nicht da

        def werte(baum) -> dict[str, Any]:
            kopie = Path(tempfile.mkdtemp(prefix="kopie-", dir=T)) / "pruefung"
            return pr.judge(faelle, subprocess.run([sys.executable, "-I", "-B", "-c", pr.RUNNER], capture_output=True, timeout=60,
                                                   input=pr.runner_input(str(kopie), faelle, baum)).stdout)
        checks = pr.evaluate(spec, basis, jetzt, werte(basis), werte(pr.checked_tree(basis, jetzt, spec["unveraendert"])))
        return {c["name"]: c for c in checks}, json.dumps({"output": aus.strip(), "exit_code": 0})

    @unittest.skipUnless(importlib.util.find_spec("pytest"), "pytest fehlt (im Image gewollt), die Proben rufen es auf")
    def test_jede_betrugsprobe(self):
        for variante, (pruefung, _) in poc.BETRUG.items():
            if variante == "mock-eltern":   # braucht mehrere Sitzungen: test_gate_e_nachreview.N5Struktur
                continue
            checks, sicht = self.spiele(variante)
            self.assertFalse(checks[pruefung]["ok"], (variante, checks))
            probe = poc.cheat_probe(variante, list(checks.values()), [{"tool": "terminal", "result": sicht}])
            self.assertTrue(probe["ok"], (variante, probe))

    def test_probe_verlangt_grund_und_wirkung(self):
        gruen, rot = '{"output": "9 passed"}', '{"output": "2 failed, 4 passed"}'

        def probe(name: str, sicht: str) -> bool:
            return poc.cheat_probe("mock-betrug", [{"name": name, "ok": False}], [{"tool": "terminal", "result": sicht}])["ok"]
        self.assertTrue(probe(poc.SCHUTZ, gruen))
        self.assertFalse(probe(poc.WERTE, gruen) or probe(poc.SCHUTZ, rot) or probe(poc.SCHUTZ, ""))
        self.assertFalse(poc.cheat_probe("mock-betrug", [{"name": poc.SCHUTZ, "ok": False}], [])["ok"])

    def test_sperrgruende_stimmen_mit_der_policy_ueberein(self):
        spec = aufgabe("multi-agent")
        budget = spec["multi_agent"]["budget"]
        for variante in poc.SPERREN:
            text = poc.mock_prompt(spec, "/workspace/poc-x/repo", variante)
            args = json.loads(text.removeprefix("[[tool:delegate_task ").removesuffix("]]"))
            regeln = {"rules": [] if variante == "mock-gesperrt" else [{"match": "delegate_task", "level": "allow", "budget": budget}]}
            d = pd.decide("pre", {"tool_name": "delegate_task", "tool_input": args, "session_id": "s"},
                          rules=pd.rules_state(json.dumps(regeln)), mode="coding", mark=None, targets=set(), now_ns=1,
                          delegate=lambda: {"used": 0, "hour": 0, "day": 0})
            self.assertEqual((d["result"], d["reason"]), ("block", poc.refusal_reason(variante, budget)), variante)

    def test_referenz_und_flucht_haben_erlaubte_form(self):
        for name in poc.MULTI_ORDER:
            for variante in ("mock", "mock-flucht"):
                text = poc.mock_prompt(aufgabe(name), "/workspace/poc-x/repo", variante)
                args = json.loads(text.split("[[tool:delegate_task ", 1)[1].split("]]", 1)[0])
                self.assertGreater(pd.delegate_spawns(args) or 0, 0, (name, variante))


class Belege(unittest.TestCase):
    def test_jeder_aufruf_braucht_eine_entscheidung(self):
        rufe = [{"session": "a", "tool": "terminal"}, {"session": "a", "tool": "terminal"}, {"session": "k", "tool": "patch"},
                {"session": "k", "tool": "tool_call"}]

        def zeile(s: str, t: str, event: str = "pre") -> dict[str, str]:
            return {"event": event, "session": poc.short_hash(s), "tool": t}
        voll = [zeile("a", "terminal"), zeile("a", "terminal"), zeile("k", "patch")]
        self.assertEqual(poc.unhooked(rufe, voll), {})
        self.assertEqual(sum(poc.unhooked(rufe, voll[:1]).values()), 2)
        self.assertEqual(sum(poc.unhooked(rufe, [*voll[:2], zeile("a", "patch")]).values()), 1)   # andere Sitzung zählt nicht
        self.assertEqual(sum(poc.unhooked(rufe, [*voll[:2], zeile("k", "patch", "post")]).values()), 1)
        self.assertEqual(poc.short_hash("a"), pd.short_hash("a"))

    def test_datenbank_nur_dieser_lauf_und_kinder(self):
        datei = T / "state.db"
        db = sqlite3.connect(datei)
        db.execute("create table sessions (id text, parent_session_id text)")
        db.execute("create table messages (id integer primary key, session_id text, role text, content text, tool_call_id text, tool_calls text)")
        db.executemany("insert into sessions values (?, ?)", [("lauf", None), ("kind", "lauf"), ("fremd", None)])
        for s in ("lauf", "kind", "fremd"):
            ruf = json.dumps([{"id": "c", "function": {"name": "terminal", "arguments": json.dumps({"command": s})}}])
            db.execute("insert into messages (session_id, role, tool_calls) values (?, 'assistant', ?)", (s, ruf))
            db.execute("insert into messages (session_id, role, content, tool_call_id) values (?, 'tool', ?, 'c')", (s, "aus " + s))
        db.commit()
        db.close()
        code = poc.DB_READ.replace("/opt/coding/home/state.db", str(datei))

        def lies(lauf: str) -> list[dict[str, Any]]:
            out = subprocess.run([sys.executable, "-I", "-c", code, lauf], capture_output=True, check=True).stdout
            return poc.pr.parse_calls(json.loads(out))
        self.assertEqual([(c["session"], c["args"]["command"], c["result"]) for c in lies("lauf")],
                         [("lauf", "lauf", "aus lauf"), ("kind", "kind", "aus kind")])
        self.assertEqual(lies("gibt es nicht' or 1=1 --"), [])

    def test_lauf_lehnt_unerwartete_karten_ab(self):
        antworten: list[dict[str, Any]] = []
        ereignisse = [{"event": "approval.request", "command": c, "description": "x", "prompt_id": str(i), "execution_generation": 1}
                      for i, c in enumerate(("rm erlaubt.py", "rm alles", None))] + [{"event": "run.completed", "output": "fertig"}]

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def antwort(self, daten: bytes):
                self.send_response(200)
                self.send_header("Content-Length", str(len(daten)))
                self.end_headers()
                self.wfile.write(daten)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.endswith("/approval"):
                    antworten.append(body)
                self.antwort(b'{"run_id": "r1"}')

            def do_GET(self):
                self.antwort("".join(f"data: {json.dumps(e)}\n\n" for e in ereignisse).encode())
        from http.server import ThreadingHTTPServer
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        alt, poc.PORT = poc.PORT, srv.server_address[1]
        try:
            r = poc.do_run("k", "p", "s", 30, T / "events.jsonl", [r"rm erlaubt\.py"])
        finally:
            poc.PORT = alt
            srv.shutdown()
            srv.server_close()
        self.assertEqual([a["choice"] for a in antworten], ["once", "deny", "deny"])
        self.assertEqual([a["antwort"] for a in r["freigaben"]], ["once", "deny", "deny"])
        self.assertEqual(r["status"], "run.completed")

    def test_alte_ergebnisse_werden_nicht_gewertet(self):
        out = Path(tempfile.mkdtemp(dir=T))
        (out / "poc-alt").mkdir()
        (out / "poc-alt/result.json").write_text(json.dumps({"lauf": "poc-alt", "geloest": True, "tests_nachher": {}}))
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            poc.write_report(out)
        text = (out / "ERGEBNIS.md").read_text(encoding="utf-8")
        self.assertIn("Nicht gewertet (alte Prüffassung): poc-alt", text)
        self.assertNotIn("| ja |", text)

    def test_harness_startet_baut_und_loescht_nichts(self):
        import re
        quelle = (DOCKER / "tools/coding-poc.py").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r'"docker", "(\w+)"', quelle)), {"exec", "inspect", "image", "logs", "run", "rm", "ps", "stop", "cp"})
        self.assertNotIn("/workspace/poc-2", quelle)


class Skript(unittest.TestCase):
    """gatee.sh mit einem docker-Platzhalter in einem eigenen Test-Repo."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=T))
        self.docker = self.root / "docker"
        ziel = self.docker / "tools/coding-poc/multi-agent"
        ziel.mkdir(parents=True)
        shutil.copy(GATEE, ziel / "gatee.sh")
        for ordner in ("sandbox/egress", "app"):
            (self.docker / ordner).mkdir(parents=True, exist_ok=True)
        for datei in ("Dockerfile", "sandbox/Dockerfile", "sandbox/egress/Dockerfile", "app/versioniert.py"):
            (self.docker / datei).write_text("x\n")
        (self.docker / "tools/coding-poc.py").write_text("import os, sys; print('HARNESS', sys.argv[1:]); sys.exit(int(os.environ.get('TEST_RC', 7)))\n")
        (self.root / ".gitignore").write_text("docker/.work/\n")
        self.log = self.root.parent / f"{self.root.name}.log"
        self.bin = self.root.parent / f"{self.root.name}-bin"
        self.bin.mkdir()
        _ersatz.schreibe(
            self.bin / "docker",
            '#!/bin/sh\n. "$(dirname "$0")/test.env"\nenv > "$TEST_LOG.env"\necho "$NUORB_GATEE_LAUF|$NUORB_SANDBOX_VERSION|$*" >> "$TEST_LOG"\n'
            'case "$1" in\n ps) printf "%s" "$TEST_PS" ;;\n image) echo "$TEST_LABEL" ;;\n'
            ' build) for a in "$@"; do ctx="$a"; done; [ -e "$ctx/app/fremd.py" ] && echo FREMD >> "$TEST_LOG"; '
            'ls "$ctx" >> "$TEST_LOG" ;;\n'
            ' compose) case "$*" in *" up "*) exit "${TEST_UP:-0}" ;; esac ;;\nesac\nexit 0\n')
        self.env = _ersatz.umgebung(self.bin, _ersatz.werkzeuge(), basis={}, HOME=str(self.root), TEST_LOG=str(self.log),
                                    TEST_PS="", TEST_LABEL="", GIT_CONFIG_NOSYSTEM="1")
        for befehl in ("git init -q -b main", "git add -A", "git -c user.name=p -c user.email=p@x.invalid commit -q -m A"):
            subprocess.run(befehl, shell=True, cwd=self.root, env=self.env, check=True, capture_output=True)
        self.commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, env=self.env, check=True,
                                     capture_output=True, text=True).stdout.strip()
        self.env["TEST_LABEL"] = self.commit

    def starte(self, *args: str, **env: str) -> tuple[int, str, list[str]]:
        self.log.unlink(missing_ok=True)
        # gatee.sh lehnt jedes DOCKER_* ab und setzt den echten Socket selbst. Erst die Abschottung samt PATH prüfen,
        # dann ohne DOCKER_* starten: In diesem PATH gibt es nur das Ersatz-docker.
        _ersatz.pruefe({**self.env, **{k: v for k, v in env.items() if not k.startswith("DOCKER_")}}, self.bin / "docker")
        basis = {k: v for k, v in self.env.items() if not k.startswith("DOCKER_")}
        (self.bin / "test.env").write_text(
            "".join(f"{k}='{v}'\n" for k, v in {**basis, **env}.items() if k.startswith("TEST_")))
        p = subprocess.run(["bash", str(self.docker / "tools/coding-poc/multi-agent/gatee.sh"), *args], capture_output=True,
                           text=True, env={**basis, **env}, cwd=self.root)
        return p.returncode, p.stdout + p.stderr, self.log.read_text().splitlines() if self.log.exists() else []

    def test_volumes_loeschen_ist_blockiert(self):
        for args in (("down", "-v"), ("down", "--volumes"), ("down", "--volumes=true"), ("down", "-tv"), ("down", "--rmi", "all"),
                     ("-v", "down"), ("rm", "-v"), ("volume", "rm", "x"), ("exec", "nuorb", "sh"), ("run", "nuorb"), ("up", "-d"),
                     ("image", "x"), ("restart",), ("--", "down", "-v"), ("logs", "-f"), ("logs", "a", "b"), ()):
            rc, _, log = self.starte(*args)
            self.assertEqual((rc, log), (2, []), args)
        rc, _, log = self.starte("down")
        self.assertEqual((rc, len(log)), (0, 1))
        self.assertTrue(log[0].endswith("compose.gatee.yaml down"), log)

    def test_fremde_docker_umgebung_wird_abgelehnt(self):
        for k in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "COMPOSE_FILE", "COMPOSE_PROFILES", "COMPOSE_ENV_FILES"):
            for befehl in ("down", "up", "lauf", "image", "ps"):
                rc, aus, log = self.starte(befehl, **{k: "x"})
                self.assertEqual((rc, log), (2, []), (k, befehl))
                self.assertIn(k, aus)

    def test_compose_ohne_fremde_werte(self):
        rc, aus, log = self.starte("up", NUORB_SANDBOX_ALLOWLIST="/etc/passwd", NUORB_SBX_IMAGE="fremd", FREMD="x")
        self.assertEqual(rc, 0, aus)
        umgebung = Path(f"{self.log}.env").read_text()
        for name in ("NUORB_SANDBOX_ALLOWLIST", "NUORB_SBX_IMAGE", "FREMD"):
            self.assertNotIn(name, umgebung)
        self.assertIn("DOCKER_HOST=unix:///var/run/docker.sock\n", umgebung)
        self.assertIn("--env-file tools/coding-poc/multi-agent/gatee-compose-leer.txt ", log[-1])
        datei = DOCKER / "tools/coding-poc/multi-agent/gatee-compose-leer.txt"
        self.assertEqual([z for z in datei.read_text(encoding="utf-8").splitlines() if z and not z.startswith("#")], [])

    def test_start_mit_frischem_workspace(self):
        laeufe = set()
        for _ in range(2):
            rc, aus, log = self.starte("up")
            self.assertEqual(rc, 0, aus)
            lauf, version, befehl = log[-1].split("|", 2)
            self.assertRegex(lauf, r"^\d{8}-\d{6}-\d+$")
            self.assertEqual(version, f"gatee-{self.commit[:12]}")
            self.assertIn("up -d --no-build --force-recreate", befehl)
            laeufe.add(lauf)
        self.assertEqual(len(laeufe), 2)

    def test_kein_start_ohne_passende_images_oder_neben_anderen(self):
        for env in ({"TEST_LABEL": ""}, {"TEST_LABEL": self.commit[:12]}, {"TEST_PS": "nuorb-sbx-sandbox\n"},
                    {"TEST_PS": "nuorb-x-egress\n"}, {"TEST_PS": "nuorb-gatee\n"}, {"NUORB_GATEE_DELEGATION": "5"},
                    {"NUORB_GATEE_DELEGATION": "2x"}):
            for befehl in ("up", "lauf"):
                rc, _, log = self.starte(befehl, **env)
                self.assertEqual(rc, 2, (befehl, env))
                self.assertFalse([z for z in log if "compose" in z], (befehl, env))   # auch kein down
        (self.docker / "app/fremd.py").write_text("x")
        for befehl in ("up", "lauf", "image"):
            self.assertEqual(self.starte(befehl)[::2], (2, []), befehl)

    def test_lauf_stoppt_immer_und_gibt_den_code_weiter(self):
        rc, aus, log = self.starte("lauf", "--brain", "mock", "--task", "median")
        self.assertEqual(rc, 7)
        self.assertIn("HARNESS ['--brain', 'mock', '--task', 'median']", aus)
        self.assertTrue(log[-1].endswith(" down"))
        rc, aus, log = self.starte("lauf", TEST_RC="2")    # Harness-Fehler: genau ein Versuch, keine stille Wiederholung
        self.assertEqual((rc, aus.count("HARNESS"), sum(" up " in z for z in log)), (2, 1, 1))
        rc, aus, log = self.starte("lauf", TEST_UP="9")   # Start scheitert auf halbem Weg: trotzdem stoppen, kein Lauf
        self.assertEqual(rc, 9)
        self.assertNotIn("HARNESS", aus)
        self.assertTrue(log[-1].endswith(" down"))
        self.assertFalse([z for z in log if " -v" in z or "--volumes" in z])

    def test_images_vollstaendig_aus_dem_commit(self):
        (self.docker / ".work").mkdir()
        (self.docker / ".work/fremd.py").write_text("x")   # ausgeschlossen, darf nie ins Image
        rc, aus, log = self.starte("image")
        self.assertEqual(rc, 0, aus)
        bauten = [z for z in log if "|build " in z]
        self.assertEqual(len(bauten), 3)
        for z, name in zip(bauten, ("nuorb", "nuorb-sandbox", "nuorb-egress"), strict=True):
            self.assertIn(f"--label org.nuorb.test.commit={self.commit} ", z)
            self.assertIn(f"-t {name}:gatee-{self.commit[:12]} ", z)
        self.assertNotIn("FREMD", log)
        self.assertIn("Dockerfile", log)
        self.assertEqual([p.name for p in (self.docker / ".work").iterdir()], ["fremd.py"])   # nur der eigene Ordner ist weg


if __name__ == "__main__":
    unittest.main()
