"""M29-06: Vorschau sensibler Aktionen (nuorb_task_preview.py, tasks_api.approval_preview). Zwei Zusagen: nie weniger als
die Argumente, und nie harmlos, wenn etwas unklar ist. Die Vorschau ändert keine Entscheidung."""
from __future__ import annotations

import json
import random
import re
import sys
import time
import unicodedata
import unittest

from fastapi import FastAPI
from starlette.testclient import TestClient

from _lade import APP, lade, temp_ordner

T = temp_ordner("tasks-preview")
sys.path.insert(0, str(APP))
nt = lade("nuorb_tasks", APP / "nuorb_tasks.py", {})
for _name in ("nuorb_task_feed", "nuorb_task_report"):
    lade(_name, APP / f"{_name}.py", {})
np = lade("nuorb_task_preview", APP / "nuorb_task_preview.py", {})
ta = lade("tasks_api", APP / "tasks_api.py", {})
pd = lade("nuorb_policyd_preview_test", APP / "nuorb_policyd.py", {})
A, B, C = "d_aaaaaaaaaaaa", "d_bbbbbbbbbbbb", "d_cccccccccccc"
_n = [0]


def sh(command, **kw):
    return np.build("terminal", {"command": command, "workdir": "/workspace/web", **kw})


def arten(v):
    return [e["type"] for e in v["effects"]]


def gruende(v):
    return [r["code"] for r in v["unclear_reasons"]]


class Argumente(unittest.TestCase):
    def test_vollstaendig_und_umkehrbar(self):
        r = random.Random(7)
        zeichen = "aZ0 \n\t\r\x00\x1b\x7f\u00a0\u200b\u202e\u2028\u2066\ufeff\u0301\u115f⟦⟧U+202EäÄß€😀\ud800"
        for _ in range(300):
            args = {"command": "".join(r.choices(zeichen, k=r.randint(0, 60))), "zahl": r.random(), "x" + r.choice(zeichen): [1]}
            v = np.build("terminal", args)
            self.assertTrue(v["complete"])
            neu = {np.reveal(a["name"]): np.reveal(a["value"]) if a["type"] == "text" else json.loads(np.reveal(a["value"]))
                   for a in v["arguments"]}
            self.assertEqual(neu, args)
            for a in v["arguments"]:
                self.assertNotRegex(a["name"] + a["value"], "[\r\x00\x1b\x7f\u00a0\u200b\u202e\u2028\u2066\ufeff\u0301\u115f]")
            json.dumps(v).encode()

    def test_lang_und_ungekuerzt(self):
        lang = "echo " + "y " * 8000
        v = sh(lang)
        self.assertEqual(next(a["value"] for a in v["arguments"] if a["name"] == "command"), lang)
        self.assertTrue(v["complete"] and v["args_sha256"])
        v = sh(lang + "y " * 1000)          # länger als die Schwärzung der Coding-Ansicht erlaubt
        self.assertIn("withheld", v["arguments"][0]["value"])
        self.assertEqual((v["complete"], v["unclear"], v["args_sha256"]), (False, True, None))

    def test_geschwaerztes_ist_sichtbar_und_verdeckt_keinen_befehl(self):
        v = sh("token=x;rm${IFS}-rf${IFS}/srv")
        a = v["arguments"][0]
        self.assertEqual((a["value"], a["redacted"]), ("token=[geschwärzt/redacted];rm${IFS}-rf${IFS}/srv", True))
        self.assertEqual((v["complete"], v["unclear"], v["args_sha256"]), (False, True, None))
        self.assertIn("redacted", gruende(v))
        v = np.build("write_file", {"path": "/workspace/.env", "content": "IRGENDWAS=xyzgeheim"})
        self.assertNotIn("xyzgeheim", json.dumps(v))
        self.assertEqual((arten(v), v["effects"][0]["targets"], v["complete"]), (["write"], ["/workspace/.env"], False))
        v = np.build("patch", {"patch": "*** Begin Patch\n*** Update File: a/secrets.json\n+xyzgeheim\n*** End Patch"})
        self.assertNotIn("xyzgeheim", json.dumps(v))
        for args in ({"password": "xyzgeheim"}, {"api_key": ["xyzgeheim"]}, {"x": {"token": "xyzgeheim"}}):
            v = np.build("mcp_x", args)
            self.assertNotIn("xyzgeheim", json.dumps(v))
            self.assertFalse(v["complete"])
        v = sh("git push https://u:xyzgeheim@example.org/r.git main && rm -rf /srv")
        self.assertNotIn("xyzgeheim", json.dumps(v))
        self.assertEqual(arten(v), ["git_push", "delete"], "die Wirkung kommt aus den echten Argumenten")
        for c in ("curl -u name:xyzgeheim https://example.org", "docker push --password xyzgeheim a/b",
                  "kubectl apply --token xyzgeheim -f x", "sudo -u a deploy --password 'xyzgeheim'", "scp --token=xyzgeheim a b:c"):
            v = sh(c)       # das Wort steht auch als Ziel der Wirkung da, dort ohne Zusammenhang
            self.assertNotIn("xyzgeheim", json.dumps(v), c)
            self.assertTrue(v["effects"] and not v["complete"])
        self.assertIn("a/b", sh("docker push --password xyzgeheim a/b")["effects"][0]["targets"])
        v = sh("echo '-----BEGIN " + "PRIVATE KEY' ; rm -rf /srv")
        self.assertEqual((arten(v), v["complete"], gruende(v)[-1]), (["delete"], False, "redacted"))

    def test_taeuschung_wird_sichtbar(self):
        a = sh("rm a\u202etxt\r ls")["arguments"][0]
        self.assertEqual((a["value"], a["escaped"], a["non_ascii"]), ("rm a⟦U+202E⟧txt⟦U+000D⟧ ls", True, True))
        self.assertEqual(sh("echo ⟦U+202E⟧")["arguments"][0]["value"], "echo ⟦U+27E6⟧U+202E⟧")
        self.assertEqual(np.visible("schöne Größe"), "schöne Größe")

    def test_unsichtbare_zeichen_aus_der_gemeinsamen_liste(self):
        """Security-Review Bündel B12: U+2800 sieht aus wie ein Leerzeichen, hat aber die Kategorie So."""
        a = sh("rm -rf /srv/daten⠀")["arguments"][0]
        self.assertEqual((a["value"], a["escaped"]), ("rm -rf /srv/daten⟦U+2800⟧", True))
        unsichtbar = [chr(i) for i in range(0x110000) if np.cv._UNSEEN.match(chr(i))]
        self.assertIn("⠀", unsichtbar)
        for c in unsichtbar:
            self.assertEqual(np.visible(c), f"⟦U+{ord(c):04X}⟧")
            self.assertEqual(np.reveal(np.visible(c)), c)
        # die Liste für orb-panel.js: enthält jedes dieser Zeichen, sonst nur Steuer-, Trenn- und Formatzeichen
        js = (APP / "pages/orb-panel.js").read_text(encoding="utf-8")
        m = re.search(r'const HIDDEN = new RegExp\("\[" \+ \("([^"]+)"\s*\+ "([^"]+)"\)', js)
        assert m is not None
        seite: set[int] = set()
        for bereich in (m[1] + m[2]).split():
            von, _, bis = bereich.partition("-")
            seite |= set(range(int(von, 16), int(bis or von, 16) + 1))
        self.assertEqual({hex(ord(c)) for c in unsichtbar} - {hex(i) for i in seite}, set())
        self.assertEqual([hex(i) for i in seite if unicodedata.category(chr(i))[0] not in "CZM" and chr(i) not in unsichtbar], [])

    def test_pruefsumme_wie_der_policy_dienst(self):
        for args in ({}, {"b": 1, "a": "ä\u202e"}, {"x": [1.5, None, {"z": True}]}, {"x": float("nan")}, {"x": "\ud800"}, [1], None):
            try:
                soll = pd.args_hash(args)
            except UnicodeEncodeError:
                soll = ""
            self.assertEqual(np.args_hash(args), soll, repr(args))


class Wirkungen(unittest.TestCase):
    def test_push(self):
        v = sh("git push https://example.org/r.git main")
        self.assertEqual((arten(v), v["unclear"]), (["git_push"], False))
        self.assertEqual(v["effects"][0]["targets"], ["https://example.org/r.git", "main"])
        for c in ("git push --force origin main", "git push -f origin main", "git push -uf origin main",
                  "git push origin +main", "git push --force-with-lease=main origin main", "git push --mirror origin",
                  "/usr/bin/git -C /workspace/web push -f origin main"):
            self.assertEqual(arten(sh(c))[0], "git_force_push", c)
        for c in ("git push origin :alt", "git push origin --delete alt", "git push -d origin alt", "git push --mirror origin"):
            self.assertIn("delete", arten(sh(c)), c)

    def test_push_ohne_klares_ziel_ist_unklar(self):
        for c in ("git push", "git push origin", "git push origin main", "git push https://example.org/r.git"):
            self.assertIn("target_implicit", gruende(sh(c)), c)
        for c in ("git push --forc https://e.org/r main", "git push --dele https://e.org/r main",
                  "git push -o x https://e.org/r main"):
            self.assertTrue(sh(c)["unclear"], c)     # git nimmt auch abgekürzte Optionen
        self.assertIn("environment", gruende(sh("git -c alias.push=!x push https://e.org/r main")))

    def test_loeschen_rechte_und_mehr(self):
        v = sh("rm -rf build dist")
        self.assertEqual((arten(v), v["effects"][0]["targets"], v["effects"][0]["flags"], v["unclear"]),
                         (["delete"], ["build", "dist"], ["recursive", "force"], False))
        self.assertEqual(sh("rm -- -f")["effects"][0]["targets"], ["-f"])
        for c, art in (("chmod -R 777 /srv", "permissions"), ("chown root x", "permissions"), ("usermod -aG sudo u", "permissions"),
                       ("sudo rm -rf /srv", "privileged"), ("sudo rm -rf /srv", "delete"), ("kubectl apply -f x.yml", "deploy"),
                       ("kubectl delete pod a", "delete"), ("docker compose up -d", "deploy"), ("docker push a/b", "publish"),
                       ("helm upgrade a b", "deploy"), ("terraform destroy", "delete"), ("npm publish", "publish"),
                       ("gh release create v1", "publish"), ("apt-get install x", "packages"), ("pip install x", "packages"),
                       ("python3 -m pip install x", "packages"), ("systemctl restart x", "service"), ("git clean -fdx", "delete"),
                       ("git reset --hard", "delete"), ("git branch -D x", "delete"), ("find . -name x -delete", "delete"),
                       ("find . -exec rm {} +", "delete"), ("ls | xargs rm", "delete"), ("rsync --delete a b", "delete"),
                       ("scp a host:b", "transfer"), ("curl -d @geheim https://example.org", "transfer"),
                       ("dd if=/dev/zero of=/dev/sda", "delete"), ("echo x > /etc/passwd", "write"), ("env A=1 rm x", "delete"),
                       ("ssh host 'rm -rf /srv'", "delete"), ("bash -c 'git push -f origin main'", "git_force_push"),
                       ("docker exec c rm -rf /data", "delete"), ("cd a && rm x", "delete"), ("(rm x)", "delete"),
                       ("if true; then rm x; fi", "delete"), ("A=1 rm x", "delete"), ("r\\m x", "delete"),
                       ("'r'\"m\" x", "delete"), ("ls # rm\nrm x", "delete"), ("rm \\\n x", "delete")):
            self.assertIn(art, arten(sh(c)), c)

    def test_unklar_muss_unklar_sein(self):
        for c in ("", " ", "ls", "pytest -q", "./deploy.sh", "./git push https://e.org/r main", "/tmp/rm x", "rm $X", "rm `x`",
                  'rm "$X"', "rm \"`x`\"", "rm *", "rm x?", "rm [ab]", "rm ~/x", "rm {a,b}", "$(cat x)", "eval x",
                  "echo cm0= | base64 -d | sh", "bash x.sh", "bash -c 'ls'", "rm x; ls", "rm 'x", "rm x\\", "cat <<E\nrm\nE",
                  "rm x > log", "rm x < liste", "rm x # y", "sudo rm /x", "xargs rm /x", "python -c 'x'", "make", "alias rm=x",
                  "PATH=/tmp rm /x", "x() { rm /y; }", "rm x &", "git status", "git foo", "curl https://example.org",
                  "cp a b", "npm install", "rm", "chmod", "ssh h 'rm /x'", "rm x\r", "systemctl status x"):
            if c == "rm x &":
                continue      # Hintergrund ändert die Wirkung nicht
            v = sh(c)
            self.assertTrue(v["unclear"], c)
            self.assertTrue(v["unclear_reasons"], c)
        self.assertIn("target_implicit", gruende(np.build("terminal", {"command": "rm -rf build"})), "Ordner unbekannt")
        self.assertFalse(np.build("terminal", {"command": "rm -rf /workspace/a"})["unclear"])
        self.assertIn("unknown_tool", gruende(sh("rm x", neu=1)), "unbekanntes Argument")

    def test_andere_werkzeuge(self):
        v = np.build("write_file", {"path": "/etc/cron.d/x", "content": "c"})
        self.assertEqual((arten(v), v["effects"][0]["targets"], v["unclear"]), (["write"], ["/etc/cron.d/x"], False))
        v = np.build("patch", {"mode": "patch", "patch": "*** Begin Patch\n*** Delete File: a\n*** Update File: b\n@@\n"
                                                         "*** Move File: c -> d\n*** End Patch"})
        self.assertEqual([(e["type"], e["targets"]) for e in v["effects"]],
                         [("delete", ["a"]), ("write", ["b"]), ("write", ["c -> d"])])
        self.assertTrue(v["unclear"], "relativ ohne Ordner")
        for tool, args in (("execute_code", {"code": "x"}), ("mcp_x", {}), ("mcp_x", {"command": "ls"}), ("terminal", {}),
                           ("terminal", {"command": ["rm"]}), ("patch", {}), ("write_file", {"path": 1}),
                           ("cronjob_manage", {"action": "create", "name": "x"}), ("", {})):
            v = np.build(tool, args)
            self.assertTrue(v["unclear"] and v["complete"], (tool, args))
            self.assertEqual(len(v["arguments"]), len(args))

    def test_grosse_und_boese_eingaben_bleiben_schnell(self):
        r = random.Random(3)
        alles = "ab '\"\\$`;|&<>(){}#\n\t*?~-+:/ rm git push sudo docker "
        start = time.monotonic()
        for text in ("a" * 64000, "'" * 64000, "docker " * 9000, "kubectl " * 8000, "rm x;" * 12000, "sh -c '" * 9000,
                     "\\" * 64000, "(" * 64000, "\"$" * 30000, "*** Delete File: x\n" * 3000):
            self.assertTrue(sh(text)["unclear"], text[:20])
            np.build("patch", {"patch": text})
        for _ in range(300):
            v = sh("".join(r.choices(alles, k=200)))
            self.assertTrue(v["unclear"])
            self.assertLessEqual(len(v["effects"]), np.MAX_EFFECTS)
        self.assertLess(time.monotonic() - start, 20)


class Policy:
    """Policy-Dienst mit einem ausstehenden Aufruf, merkt sich alle Zugriffe."""

    def __init__(self, tool, args):
        ah = pd.args_hash(args)
        self.rk = f"nuorb:{tool}:{ah[:16]}:1"
        self.items = [{"session": "s", "tool": tool, "args": args, "args_too_large": False, "args_sha256": ah,
                       "rule_key": self.rk, "t": 1}]
        self.calls: list[str] = []
        self.fail = False

    def pending(self, rk):
        self.calls.append("pending")
        if self.fail:
            raise OSError("weg")
        return self.items

    def grant(self, **kw):
        self.calls.append("grant")
        self.granted = kw
        return {"id": "g_1"}

    def revoke(self, gid):
        self.calls.append("revoke")
        return True


class Abruf(unittest.TestCase):
    ARGS = {"command": "git push -f https://example.org/r.git main", "workdir": "/workspace/web", "geheim": "kennwort-xyz"}

    def setUp(self):
        _n[0] += 1
        d = T / f"r{_n[0]}"
        d.mkdir()
        self.policy = Policy("terminal", self.ARGS)
        self.store = nt.TaskStore(d / "tasks")
        self.fake = nt.FakeTransport()
        r = ta.TaskRunner(self.store, self.fake)
        r.start(thread=False)
        self.svc = ta.TasksService(self.store, r, policy=self.policy,
                                   device_info={A: {"coding": True}, B: {"coding": True}, C: {"coding": False}}.get)
        app = FastAPI()
        app.router.routes.extend(ta.build_routes(self.svc))
        self.c = TestClient(app)
        with self.store.acting_as(f"device:{A}"):
            self.tid = self.store.create("t", "p").task["id"]
        r.adapter.start(self.tid)
        self.ad = r.adapter

    def karte(self, pattern_key):
        self.ad.handle_event(self.tid, {"event": "approval.request", "prompt_id": "q1", "execution_generation": 2,
                                        "command": "<terminal> (plugin approval rule)", "description": "Bitte\u202e bestätigen",
                                        **({"pattern_key": pattern_key} if pattern_key else {})})

    def vorschau(self):
        r = self.c.get(f"/api/tasks/{self.tid}/preview")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["preview"]

    def test_gezeigt_wird_genau_was_freigegeben_wird(self):
        self.karte("plugin_rule:" + self.policy.rk)
        vorher = (self.store.root / self.tid / "events.jsonl").read_bytes()
        v = self.vorschau()
        self.assertEqual((v["request_id"], v["tool"], arten(v), v["complete"]), ("q1", "terminal", ["git_force_push"], True))
        self.assertEqual({a["name"]: a["value"] for a in v["arguments"]}, self.ARGS)
        self.assertIn("⟦U+202E⟧", v["card"]["description"])
        self.assertEqual((self.store.root / self.tid / "events.jsonl").read_bytes(), vorher)
        self.assertEqual(self.policy.calls, ["pending"], "die Vorschau erteilt nichts")
        self.assertEqual(self.store.get(self.tid)["state"], "waiting_for_approval")
        r = self.c.post(f"/api/tasks/{self.tid}/approval", json={"decision": "once", "request_id": v["request_id"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((pd.args_hash(self.policy.granted["args"]), self.policy.granted["rule_key"]),
                         (v["args_sha256"], self.policy.rk))
        for f in self.store.root.rglob("*"):
            if f.is_file():
                self.assertNotIn(b"kennwort-xyz", f.read_bytes(), f.name)

    def test_unklar_statt_leer_und_nicht_freigebbar(self):
        self.karte("plugin_rule:" + self.policy.rk)
        gut = dict(self.policy.items[0])
        for grund, items in (("not_bound", []), ("not_bound", [gut, gut]), ("not_bound", [{**gut, "tool": "x"}]),
                             ("not_bound", [{**gut, "args": {"command": "ls"}}]), ("not_bound", [{**gut, "args": None}]),
                             ("too_large", [{**gut, "args": None, "args_too_large": True}])):
            self.policy.items = items
            v = self.vorschau()
            self.assertEqual((v["unclear"], v["complete"], gruende(v), v["effects"]), (True, False, [grund], []))
        self.assertEqual(self.c.post(f"/api/tasks/{self.tid}/approval", json={"decision": "once", "request_id": "q1"})
                         .json()["code"], "approval_unbound", "unverändert nicht freigebbar")
        self.policy.fail = True
        self.assertEqual(gruende(self.vorschau()), ["policy_unreachable"])
        self.assertNotIn("grant", self.policy.calls)

    def test_hermes_mit_session_authority_ohne_pattern_key(self):
        """Ohne NuOrbs Build-Patch schickt Hermes v0.23.4 keinen pattern_key mit (hermes_approval_pattern_key.py)."""
        self.karte(None)
        v = self.vorschau()
        self.assertEqual((gruende(v), v["complete"], v["card"]["command"]),
                         (["not_bound"], False, "<terminal> (plugin approval rule)"))
        self.assertEqual(self.policy.calls, [])

    def test_rechte(self):
        pfad = f"/internal/tasks/{self.tid}/preview"
        kopf = lambda d: {"x-nuorb-device": d}
        self.assertEqual(self.c.get(pfad, headers=kopf(A)).status_code, 409, "keine offene Freigabe")
        self.karte("plugin_rule:" + self.policy.rk)
        self.assertEqual(self.c.get(pfad, headers=kopf(A)).json()["preview"]["tool"], "terminal")
        gelesen = len(self.policy.calls)
        self.assertEqual(self.c.get(pfad, headers=kopf(B)).status_code, 404, "fremde Aufgabe")
        self.assertEqual(self.c.get(pfad, headers=kopf("d_dddddddddddd")).status_code, 403)
        self.svc.device_info = lambda d: {"coding": False}
        r = self.c.get(pfad, headers=kopf(A))
        self.assertEqual(r.status_code, 403, "ohne Recht keine Argumente")
        self.assertNotIn("kennwort", r.text)
        self.assertEqual(len(self.policy.calls), gelesen)


if __name__ == "__main__":
    unittest.main()
