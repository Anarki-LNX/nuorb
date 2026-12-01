"""Zugangsdaten in Aufgaben: Panel und Geräte bekommen nur Gefiltertes, sichtbar gekennzeichnet (nuorb_task_redact.py).
Die Geheimnisse hier sind erfunden. Die Erkennung kommt aus nuorb_code_view, geprüft werden beide Module zusammen."""
from __future__ import annotations

import inspect
import json
import re
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from fastapi import FastAPI
from starlette.testclient import TestClient

from _lade import APP, HIER, lade, temp_ordner

T = temp_ordner("tasks-geheim")
sys.path.insert(0, str(APP))
for _name in ("nuorb_tasks", "nuorb_code_view", "nuorb_task_redact", "nuorb_task_feed", "nuorb_task_report", "nuorb_task_preview"):
    if (APP / f"{_name}.py").exists():
        lade(_name, APP / f"{_name}.py", {})
nt = sys.modules["nuorb_tasks"]
rd, nf = sys.modules["nuorb_task_redact"], sys.modules["nuorb_task_feed"]
cv, F = sys.modules["nuorb_code_view"], rd.Filter
ta = lade("tasks_api", APP / "tasks_api.py", {})
pd = lade("nuorb_policyd_geheim_test", APP / "nuorb_policyd.py", {})
A = "d_aaaaaaaaaaaa"
_n = [0]
KOPF = "-----BEGIN " + "RSA PRIVATE KEY-----"
PEM = KOPF + "\n" + "\n".join("Qx7" * 21 for _ in range(4)) + "\n-----END RSA PRIVATE KEY-----"
ENV = ("--- a/.env\n+++ b/.env\n@@ -1 +1,2 @@\n-ALT_WERT=envaltgeheim\n+IRGENDWAS=envneugeheim\n+HARMLOS=envdrittgeheim\n")
CODE = ("--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,3 @@\n import os\n-x = 1\n+x = 2\n+DB_PASSWORD = \"codegeheim mit leer\"\n")
PEMDIFF = ("--- /dev/null\n+++ b/notiz.txt\n@@ -0,0 +1,6 @@\n" + "".join(f"+{z}\n" for z in PEM.split("\n")))
GEHEIM = ("envaltgeheim", "envneugeheim", "envdrittgeheim", "codegeheim", "Qx7Qx7", "argumentgeheim", "ausgabegeheim",
          "geteiltgeheim", "catgeheim", "fehlergeheim", "fragegeheim", "steuergeheim", "titelgeheim", "kartegeheim",
          "promptgeheim")


def neu(ereignisse=()):
    _n[0] += 1
    d = T / f"r{_n[0]}"
    d.mkdir()
    store = nt.TaskStore(d / "tasks")
    fake = nt.FakeTransport([list(ereignisse)])
    r = ta.TaskRunner(store, fake)
    r.start(thread=False)
    svc = ta.TasksService(store, r, device_info=lambda did: {"coding": True} if did == A else None)
    app = FastAPI()
    app.router.routes.extend(ta.build_routes(svc))
    return store, fake, r, svc, TestClient(app)


def werkzeug(i, tool, preview, ergebnis="", error=False):
    return [{"event": "tool.started", "tool": tool, "tool_call_id": f"c{i}", "preview": preview},
            {"event": "tool.completed", "tool": tool, "tool_call_id": f"c{i}", "preview": ergebnis, "error": error}]


def diff(i, path, text):
    return werkzeug(i, "patch", path, json.dumps({"success": True, "diff": text, "files_modified": [path]}))


class Auslieferung(unittest.TestCase):
    """Alle Wege nach außen, mit Geheimnissen an jeder Stelle, an der heute Text gespeichert wird."""

    def aufgabe(self):
        self.store, self.fake, self.r, self.svc, self.c = neu([
            *diff(1, ".env", ENV), *diff(2, "app.py", CODE), *diff(3, "notiz.txt", PEMDIFF),
            *werkzeug(4, "terminal", "curl -H 'Authorization: Bearer argumentgeheim' x"),
            *werkzeug(5, "terminal", "cat config/.env", '{"output": "FREI=catgeheim", "exit_code": 0}'),
            *werkzeug(6, "terminal", "pytest --token argumentgeheim", "password=ausgabegeheim", True),
            {"event": "message.delta", "delta": "fertig: sk-abc"}, {"event": "message.delta", "delta": "defgeteiltgeheim\n"},
            {"event": "message.delta", "delta": "api_key: ausgabegeheim\nnormaler Text\n" + PEM + "\n"}])
        r = self.c.post("/internal/tasks", json={"title": "Titel token=titelgeheim", "prompt": "secret=promptgeheim", "kind": "general"},
                        headers={"x-nuorb-device": A})
        self.tid = r.json()["task"]["id"]
        self.antworten = [r.text]
        self.r.step()
        self.r.join_pumps()
        self.ad = self.r.adapter
        return self.tid

    def ev(self, **ev):
        self.ad.handle_event(self.tid, ev)

    def alle_wege(self):
        for praefix, kopf in (("/api", {}), ("/internal", {"x-nuorb-device": A})):
            for weg in ("", f"/{self.tid}?limit=2000", f"/{self.tid}/report", "/feed", f"/{self.tid}/sessions"):
                r = self.c.get(f"{praefix}/tasks{weg}", headers=kopf)
                if r.status_code != 404 or "code" in r.json():      # älterer Code kennt manche Wege nicht
                    self.antworten.append(r.text)

    def pruefen(self):
        self.assertEqual(sorted(g for g in GEHEIM if any(g in text for text in self.antworten)), [])

    def test_nichts_geht_ungefiltert_hinaus(self):
        self.aufgabe()
        self.alle_wege()
        self.ev(event="clarify.request", prompt_id="q", execution_generation=1, question="Passwort password=fragegeheim ?",
                choices=["token: fragegeheim"])
        self.alle_wege()
        self.ev(event="clarify.settled")
        r = self.c.post(f"/internal/tasks/{self.tid}/steer", json={"text": "nimm token=steuergeheim"},
                        headers={"x-nuorb-device": A})
        self.antworten.append(r.text)
        self.ev(event="approval.request", prompt_id="p", execution_generation=1, command="deploy --password kartegeheim",
                description="token=kartegeheim")
        self.alle_wege()
        self.ev(event="run.failed", error="Anmeldung mit password=fehlergeheim abgelehnt")
        self.alle_wege()
        self.pruefen()

    def test_auch_nach_der_rotation(self):
        """Der Checkpoint enthält den ganzen Zustand und steht in der Ereignisliste."""
        self.aufgabe()
        with mock.patch.object(nt, "ROTATE_AT", 100):
            self.store.record(self.tid, [{"type": "note", "data": {"text": "x"}}])
        self.assertEqual(self.store.events(self.tid)[0]["type"], "checkpoint")
        self.alle_wege()
        for aktion in ("pause", "cancel"):
            self.antworten.append(self.c.post(f"/api/tasks/{self.tid}/{aktion}", json={}).text)
        self.pruefen()

    def test_gekennzeichnet_und_original_nur_fuer_die_coding_ansicht(self):
        self.aufgabe()
        vorher = {f: f.read_bytes() for f in self.store.root.rglob("*") if f.is_file()}
        d = self.c.get(f"/api/tasks/{self.tid}?limit=2000").json()
        self.assertEqual(d, self.c.get(f"/internal/tasks/{self.tid}?limit=2000", headers={"x-nuorb-device": A}).json(),
                         "Panel und Gerät bekommen dasselbe")
        self.assertTrue(d["filtered"]["redacted"] and d["filtered"]["withheld"] and d["task"]["filtered"]["withheld"])
        diff = d["task"]["diff"]
        self.assertEqual([(w["path"], w["reason"], w["lines"]) for w in diff["withheld"]],
                         [(".env", "credentials", 3), ("notiz.txt", "private key", 6)])
        self.assertTrue(diff["filtered"] and diff["incomplete"] and "gefiltert" in diff["notes"][-1])
        self.assertIn("+++ b/.env", diff["text"], "welche Datei geändert wurde, bleibt sichtbar")
        self.assertIn("+x = 2\n", diff["text"], "normale Zeilen bleiben")
        self.assertIn(rd.WITHHELD, d["task"]["actions"]["c5"]["result"])
        self.assertEqual(d["task"]["output_tail"], rd.withheld("private key"), "wie in der Coding-Ansicht ganz")
        rep = self.c.get(f"/api/tasks/{self.tid}/report").json()["report"]
        self.assertTrue(rep["filtered"]["redacted"])
        roh = self.svc.detail_raw(self.tid, 2000)
        for g in ("envneugeheim", "catgeheim", "Qx7Qx7", "promptgeheim"):
            self.assertIn(g, json.dumps(roh), "der Admin kann im Original prüfen")
        self.assertEqual({f: f.read_bytes() for f in self.store.root.rglob("*") if f.is_file()}, vorher)
        self.assertTrue(self.store.verify_chain(self.tid)["ok"])
        pfade = {getattr(x, "path", "") for x in ta.build_routes(self.svc)}
        self.assertFalse([p for p in pfade if "raw" in p], "keine Route liefert detail_raw")

    def test_freigabe_aus_den_echten_argumenten(self):
        """Hash, Bindung und Entscheidung bleiben gleich, auch wenn die Anzeige schwärzt."""
        self.aufgabe()
        args = {"command": "deploy --password kartegeheim; rm -rf /srv"}
        rk = f"nuorb:terminal:{pd.args_hash(args)[:16]}:1"
        policy = mock.Mock()
        policy.pending.return_value = [{"session": "s", "tool": "terminal", "args": args, "args_too_large": False,
                                        "args_sha256": pd.args_hash(args), "rule_key": rk, "t": 1}]
        policy.grant.return_value = {"id": "g_1"}
        self.svc.policy = policy
        self.ev(event="approval.request", prompt_id="p", execution_generation=1, pattern_key="plugin_rule:" + rk,
                command="deploy --password kartegeheim; rm -rf /srv", description="Bitte bestätigen")
        pa = self.c.get(f"/api/tasks/{self.tid}").json()["task"]["pending_approval"]
        self.assertNotIn("kartegeheim", pa["command"])
        self.assertTrue(rd.REDACTED in pa["command"] and pa["command"].endswith("; rm -rf /srv"), pa["command"])
        self.assertEqual((pa["request_id"], pa["pattern_key"], pa["description"]), ("p", None, "Bitte bestätigen"))
        self.assertEqual(self.store.get(self.tid)["pending_approval"]["pattern_key"], "plugin_rule:" + rk,
                         "die Prüfung im Server bekommt den Schlüssel weiter")
        self.alle_wege()
        v = self.c.get(f"/api/tasks/{self.tid}/preview").json()["preview"]
        self.assertNotIn("kartegeheim", json.dumps(v))
        self.assertIn("rm -rf /srv", v["arguments"][0]["value"])
        policy.grant.assert_not_called()
        r = self.c.post(f"/api/tasks/{self.tid}/approval", json={"decision": "once", "request_id": "p"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(policy.grant.call_args.kwargs["args"], args)
        b = list(self.store.get(self.tid)["commands"].values())[-1]["binding"]
        self.assertEqual(b["args_sha256"], pd.args_hash(args))
        # Der Hash (auch sein Anfang) steht nur im Speicher. Sonst ließen sich kurze Geheimnisse durch Ausprobieren erraten.
        self.assertIn(rk, json.dumps(self.svc.detail_raw(self.tid, 2000)))
        self.antworten.append(r.text)
        self.alle_wege()
        for text in self.antworten:
            self.assertNotIn(pd.args_hash(args)[:8], text)
        d = self.c.get(f"/api/tasks/{self.tid}?limit=2000").json()
        soll = {k: v for k, v in b.items() if k not in ("rule_key", "args_sha256")}
        self.assertTrue({"grant_id", "by", "tool"} <= set(soll))
        self.assertEqual(list(d["task"]["commands"].values())[-1]["binding"], soll)
        self.assertIn(soll, [e["data"].get("binding") for e in d["events"] if e["type"] == "command"])

    def test_alte_datei_wird_gefiltert_gelesen(self):
        store, fake, r, svc, c = neu()
        tid = "t_8ac0249571aaec01"
        ziel = store.root / tid
        ziel.mkdir(mode=0o700)
        for f in (HIER / "alte_aufgabe" / tid).iterdir():
            (ziel / f.name).write_bytes(f.read_bytes())
            (ziel / f.name).chmod(0o600)
        d = c.get(f"/api/tasks/{tid}?limit=2000").json()
        self.assertEqual(d["task"]["state"], "interrupted")
        self.assertEqual(d["events"][0]["type"], "checkpoint")
        self.assertIn(rd.WITHHELD, d["events"][0]["data"]["state"])
        self.assertEqual(d["task"]["diff"]["text"], store.get(tid)["diff"]["text"], "harmloser Diff unverändert")
        self.assertNotIn("filtered", d["task"]["diff"])


class BeideModule(Auslieferung):
    """Aufgaben-Routen und Coding-Ansicht zusammen, mit der echten Route POST /api/code/tasks/{tid}."""

    def setUp(self):
        self.aufgabe()
        self.log: list[str] = []
        self.audit_kaputt = False

        def audit(who, what):
            if self.audit_kaputt:
                raise OSError("voll")
            self.log.append(what)
        adm = SimpleNamespace(session_of=lambda r: {"x": 1}, who=lambda r: "192.168.1.50", audit=audit,
                              TOKEN_PATTERNS=[], env_secret_values=lambda: [])
        app = FastAPI()
        app.router.routes.extend(cv.routes(adm, lambda: None, self.svc.detail_raw))
        self.code = TestClient(app)

    def ansicht(self, *reveal):
        return self.code.post(f"/api/code/tasks/{self.tid}", json={"reveal": list(reveal)})

    def klicks(self, d):
        """(Kennung, Text des Originals) für jeden Eintrag, zu dem es einen Klick gibt."""
        return [f["key"] for f in d["diff"]["files"] if f["secret"] != "key" and (f["withheld"] or f["shown"] == "redacted")] \
            + [x["key"] for x in [*d["terminal"]["entries"], *d["previews"].values()] if x["key"]]

    def test_jedes_original_erst_nach_klick_und_audit(self):
        r = self.ansicht()
        for g in GEHEIM:
            self.assertNotIn(g, r.text)
        self.assertEqual(self.log, [])
        kennungen = self.klicks(r.json())
        alle = self.ansicht(*kennungen)
        for g in ("envneugeheim", "codegeheim", "argumentgeheim", "catgeheim", "ausgabegeheim"):
            self.assertIn(g, alle.text, "das Original kommt nach dem Klick")
        self.assertNotIn("Qx7Qx7", alle.text, "ein privater Schlüssel nie")
        self.assertEqual(len(self.log), len(kennungen), "je Original ein Eintrag")
        for k in kennungen:                       # einzeln: nie ein Original ohne eigenen Eintrag
            self.log.clear()
            self.assertEqual(self.ansicht(k).status_code, 200)
            self.assertEqual(len(self.log), 1, k)
        self.audit_kaputt = True
        for k in kennungen:
            r = self.ansicht(k)
            self.assertEqual((r.status_code, r.json()["code"]), (503, "audit"))
            for g in GEHEIM:
                self.assertNotIn(g, r.text)
        self.assertEqual(self.ansicht().status_code, 200, "ohne Klick braucht es kein Audit")
        self.pruefen()

    def test_gleiche_ereignisse_und_zuordnung(self):
        """seq, type und Anzahl bleiben, sonst landet eine Vorschau beim falschen Ereignis."""
        self.store.record(self.tid, [{"type": "action.started", "data": {"id": f"m{i}", "tool": "terminal",
                                                                         "preview": f"echo {i} --password argumentgeheim"}}
                                     for i in range(3)])      # mehrere einer Art in einer Protokollzeile
        self.ev(event="approval.request", prompt_id="p", execution_generation=1, command="x --password kartegeheim")
        for limit in (5, 150, 2000):
            roh = self.svc.detail_raw(self.tid, limit)["events"]
            for quelle in ("admin", f"device:{A}"):
                oeff = self.svc.detail(self.tid, limit, quelle)["events"]
                self.assertEqual([(e["seq"], e["ts"], e["type"]) for e in oeff], [(e["seq"], e["ts"], e["type"]) for e in roh])
                a, b = (cv.preview_view(x, cv.Redactor()) for x in (roh, oeff))
                self.assertEqual(set(a), set(b), "jede Vorschau gehört zum selben Ereignis")
        for i, k in enumerate(("3", "2", "1")):
            seq = next(e["seq"] for e in roh if e["data"].get("id") == "m0")
            self.assertIn(f"echo {i} ", a[f"{seq}|action.started|{k}"]["command"])
        self.store.record(self.tid, [{"type": "note", "data": {"text": "x"}}])
        self.alle_wege()
        self.pruefen()

    def test_geraete_erreichen_das_original_nie(self):
        for r in ta.build_routes(self.svc):
            self.assertNotIn("code", r.path)
        self.assertNotIn("source", inspect.signature(self.svc.detail_raw).parameters)
        for datei in ("tasks_api.py", "ui_tasks.py", "ui_main.py"):
            text = (APP / datei).read_text()
            self.assertNotIn("svc.detail_raw", text)
            self.assertNotIn("/api/code/", "\n".join(z for z in text.split("\n") if "fwd.call" in z))
        panel = (APP / "admin_main.py").read_text()
        self.assertEqual(panel.count("detail_raw("), 1)
        self.assertIn("CODE_ROUTES = nuorb_code_view.routes(", panel[:panel.index("detail_raw(")][-500:])
        kopf = {"x-nuorb-device": A}
        for weg in (f"/internal/code/tasks/{self.tid}", f"/internal/tasks/{self.tid}/detail_raw"):
            self.assertIn(self.c.get(weg, headers=kopf).status_code, (404, 405))
            self.assertIn(self.c.post(weg, json={}, headers=kopf).status_code, (404, 405))

    def test_nur_eine_erkennung(self):
        self.assertIs(rd.cv, cv, "das Aufgabenmodul benutzt die Erkennung der Coding-Ansicht")
        for datei in APP.glob("*.py"):
            if datei.name != "nuorb_code_view.py":
                self.assertNotRegex(datei.read_text(), r"def sensitive\(|_SECRET_NAMES\s*=", datei.name)
        for pfad in (".env", "a/.env.local", ".​env", "．env", "id_ed25519.bak", "c.pem", ".ssh/config", "a/server.key",
                     "secrets.yaml", "credentials.json", "terraform.tfvars"):
            self.assertTrue(cv.sensitive(pfad), pfad)
            text = f"--- a/{pfad}\n+++ b/{pfad}\n@@ -1 +1 @@\n-A=xyz\n+B=xyz\n"
            self.assertTrue(cv.diff_view({"text": text})["files"][0]["withheld"], pfad)
            aus, held = F().diff(text)
            self.assertTrue(held and "xyz" not in aus, pfad)
            self.assertIn(rd.WITHHELD, F().result(f"cat {pfad}".replace("​", ""), "xyz") if "​" not in pfad else rd.WITHHELD)
        for pfad in ("app.py", ".env.example", "keyboard.py", "token.py"):
            self.assertIsNone(cv.sensitive(pfad), pfad)

    def test_bekannte_werte_und_ausfall_der_schwaerzung(self):
        f = rd.Factory(lambda: ["ganz geheimer wert"], lambda: [re.compile("(nur)-muster")])
        self.assertEqual(f().text("x ganz geheimer wert nur-muster"), f"x {rd.REDACTED} nur{rd.REDACTED}")
        self.assertIs(f().red.cache, f().red.cache, "unveränderte Werte: schon Geschwärztes wird weiterverwendet")

        def kaputt():
            raise OSError("Dateidienst weg")
        self.svc.filters = rd.Factory(kaputt)
        d = self.svc.detail(self.tid, 2000, f"device:{A}")
        self.assertEqual((d["task"]["id"], d["task"]["state"], d["task"]["session_id"]),
                         (self.tid, "running", self.store.get(self.tid)["session_id"]), "Kennungen und Zustand bleiben")
        self.assertIn(rd.WITHHELD, d["task"]["title"])
        self.assertIn(rd.WITHHELD, d["task"]["output_tail"])
        self.assertNotIn("normaler Text", json.dumps(d))


class Text(unittest.TestCase):
    def test_wird_geschwaerzt(self):
        for t in ('password=GEHEIM', 'DB_PASSWORD: "GEHEIM mit leer"', "{\"api_key\": \"a\\\"GEHEIM\"}", "x-api-key: GEHEIM",
                  '{\\"token\\": \\"GEHEIM x\\"}', "Authorization: Basic GEHEIM==", "Authorization: Bearer GEHEIM",
                  "--password GEHEIM", "--api-key='GEHEIM x'", "curl -u name:GEHEIM x", "https://name:GEHEIM@example.org",
                  "client_secret => 'GEHEIM'", 'password="GEHEIM ohne Ende', "PGPASSWORD=GEHEIM psql", "Cookie: sid=GEHEIM",
                  "postgres://:GEHEIM@db/x", "aws_secret_access_key = GEHEIM", "sk-GEHEIMGEHEIM", "ghp_GEHEIMGEHEIM"):
            aus = F().text(t)
            self.assertNotIn("GEHEIM", aus, t)
            self.assertIn(rd.REDACTED, aus, t)
        self.assertNotIn("GEHEIM", F().text(f"token={rd.REDACTED}GEHEIM"), "eine nachgemachte Marke hebt nichts auf")

    def test_bleibt_stehen(self):
        for t in ("", "normaler Text", "a = b + c", "http://192.168.1.50:8443/x", "a *** b",
                  "git commit -m 'fix'", "sk-learn"):
            self.assertEqual(F().text(t), t)

    def test_schluessel_auch_gekuerzt(self):
        zeile = "Qx7" * 21
        for t in (PEM, PEM.replace("\n", "\\n"), PEM[:200], PEM[40:], PEM.split("-----END")[0], KOPF + "\n" + zeile,
                  "\n".join([zeile] * 3), "\n".join(["+" + zeile] * 4), "a\n" + PEM + "\nb"):
            aus = F().text(t)
            self.assertNotIn("Qx7Qx7", aus, t[:30])
            self.assertIn(rd.WITHHELD, aus)

    def test_erst_schwaerzen_dann_kuerzen(self):
        for ende in ("…", "..."):
            aus = F().text("x " * 250 + "sk-abc" + ende)      # beim Speichern mitten im Token gekürzt
            self.assertNotIn("sk-abc", aus)
            self.assertTrue(aus.endswith(rd.CUT))
        self.assertEqual(F().text("läuft..."), "läuft...")
        aus = F().output("resttoken\nZeile zwei\nsk-ab", limit=10, running=True)
        self.assertEqual(aus, f"{rd.CUT}\nZeile zwei\n{rd.CUT}")
        self.assertEqual(F().output("ohneZeilenende", limit=5, running=False), rd.CUT + "\n")
        self.assertEqual(F().output("fertig wort", limit=99, running=False), "fertig wort")
        lang = F().output("Zeile eins\n" * 2900, limit=nt.MAX_OUTPUT_TAIL, running=False)
        self.assertTrue(lang.startswith(rd.CUT) and lang.endswith("Zeile eins\n"), "lang heißt gekürzt, nicht ganz weg")
        self.assertNotIn("geheimes", nf.clean_title("a" * 70 + " password=geheimes" + "x" * 50))

    def test_karte_verdeckt_keinen_befehl(self):
        for t in ("token=x;rm y", "password=$(rm y)", 'secret="a`rm y`"', "api_key=x&&rm y", "token=x|rm y", "token=x\nrm y",
                  "https://a:x;rm y@b", "Authorization: Bearer x;rm y", "--password x; rm y", "-u a:x;rm y", "token=x>rm y",
                  "password='x';rm y"):
            self.assertIn("rm y", F().card(t), t)
        self.assertEqual(F().card("echo " + KOPF + "; rm y"), rd.withheld("private key"), "dann ganz und sichtbar")

    def test_karte_mit_bekanntem_wert_und_shell_zeichen(self):
        """Security-Review Bündel B11: je Stück zwischen Shell-Zeichen ist der Wert nicht erkennbar."""
        for wert in ("vorn1234;hinten5678", "ab$cd\"ef`gh'ij", "zeile\\eins&zwei"):
            f = F(cv.Redactor(lambda wert=wert: [wert]))
            for text in (f"curl -H {wert} x", json.dumps({"h": wert}), f"x {wert[:-3]}…", wert.replace("e", "e​")):
                self.assertEqual(f.card(text), rd.withheld("credentials"), (wert, text))
            self.assertIn("rm y", f.card("echo a; rm y"), "ohne den Wert bleibt die Karte lesbar")

    def test_ergebnisse(self):
        for args, res in ((".env L1-9", "FREI=xyz"), ("cat a/.env", "FREI=xyz"), ("", json.dumps({"diff": ENV + "xyz"})),
                          (None, "FREI=xyz"), ("x", '{"success": true, "diff": "--- a/.env\\n+++ b/.env\\n+FREI=xyz'),
                          ("y", json.dumps({"password": "xyz", "n": {"token": "xyz"}}))):
            self.assertNotIn("xyz", F().result(args, res), args)
        self.assertEqual(F().result("ls -a", "a\n.env"), "a\n.env", "nur der Name ist kein Geheimnis")

    def test_kennungen_bleiben(self):
        ids = {"id": "token=abc", "request_id": "secret:1", "session_id": "password=x", "pattern_key": "plugin_rule:x"}
        self.assertEqual(F().walk(ids), ids)
        self.assertEqual(F().walk({"tokens_in": 5, "x": [1.5, None, True]}), {"tokens_in": 5, "x": [1.5, None, True]})


class Diffs(unittest.TestCase):
    def test_vorgetaeuschter_dateiwechsel(self):
        """Inhalt der .env sieht aus wie der Kopf einer harmlosen Datei."""
        for text in (
                "--- a/.env\n+++ b/.env\n@@ -1,2 +1,3 @@\n--- a/ok.py\n+++ b/ok.py\n-A=xyz\n+B=xyz\n+C=xyz\n",
                "--- a/.env\n+++ b/.env\n@@ -1 +1 @@\n--- a/ok.py\n+++ b/ok.py\n@@ -9 +9 @@\n-A=xyz\n+B=xyz\n",
                "--- a/ok.py\n+++ b/ok.py\n@@ -1 +1 @@\n--- a/.env\n+++ b/.env\n@@ -9 +9 @@\n-A=xyz\n+B=xyz\n",
                "--- a/.env\n+++ b/harmlos\n@@ -1 +1 @@\n-A=xyz\n+B=xyz\n", "--- a/harmlos\n+++ b/.env\n@@ -0,0 +1 @@\n+B=xyz\n",
                "diff --git a/.env b/.env\nindex 1..2 100644\n@@ -1 +1 @@\n-A=xyz\n+B=xyz\n"):
            aus, held = F().diff(text)
            self.assertNotIn("xyz", aus, text)
            self.assertTrue(held)

    def test_gekuerzte_stuecke(self):
        ok = "--- a/ok.py\n+++ b/ok.py\n@@ -1 +1 @@\n-1\n+sichtbar\n"
        for text in ("+B=xyz\n-A=xyz\n" + ok, "--- a/.env\n+++ b/.env\n@@ -1,9 +1,9 @@\n-A=xyz\n" + ok,
                     ok + "lose Zeile xyz\n+B=xyz\n"):
            aus, held = F().diff(text)
            self.assertEqual((aus.count("xyz"), "sichtbar" in aus, bool(held)), (0, True, True), text)

    def test_harmloser_diff_unveraendert(self):
        for text in ("--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n", "",
                     "diff --git a/a.py b/a.py\nindex 1..2 100644\n--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n x\n-y\n+z\n"
                     "\\ No newline at end of file\n--- a/b\n+++ b/b\n@@ -1 +0,0 @@\n-weg\n"):
            self.assertEqual(F().diff(text), (text, []))

    def test_bekannter_wert_an_der_kuerzung(self):
        """Security-Review Bündel B11: Diff-Zeilen erst schwärzen, dann kürzen."""
        wert = "Wz7kQp2mXv9rTb4n"
        for vorn in range(1, len(wert)):
            zeile = "- " * ((cv.MAX_LINE - vorn) // 2) + "." * ((cv.MAX_LINE - vorn) % 2) + wert
            text = f"--- a/x.txt\n+++ b/x.txt\n@@ -0,0 +1,2 @@\n+{zeile} mehr\n+letzte Zeile\n"
            red = lambda: cv.Redactor(lambda: [wert])
            aus = F(red()).diff(text)[0]
            f = cv.diff_view({"text": text}, red=red())["files"][0]
            for gezeigt in (aus, json.dumps(f["lines"])):
                self.assertNotIn(wert[:vorn], gezeigt, vorn)      # „W“ kommt sonst nirgends vor
            self.assertIn("letzte Zeile", aus)
            self.assertTrue(all(len(x[3]) <= cv.MAX_LINE for x in f["lines"]))
            self.assertTrue(all(len(x) <= cv.MAX_LINE + 1 for x in aus.split("\n")))

    def test_coding_ansicht_schwaerzt_auch_harmlose_dateien(self):
        f = cv.diff_view({"text": CODE})["files"][0]
        self.assertEqual((f["shown"], f["withheld"], len(f["lines"])), ("redacted", False, 5))
        self.assertNotIn("codegeheim", json.dumps(f))
        self.assertIn("x = 2", json.dumps(f))
        log: list[str] = []
        g = cv.diff_view({"text": CODE}, frozenset({f["key"]}), log.append)["files"][0]
        self.assertEqual((g["shown"], log), ("revealed", ["app.py"]))
        self.assertIn("codegeheim", json.dumps(g))
        mehr = CODE.replace('"codegeheim mit leer"', '"codegeheim').replace("@@ -1,2 +1,3 @@", "@@ -1,2 +1,4 @@") + '+rest"\n'
        f = cv.diff_view({"text": mehr})["files"][0]      # Wert über zwei Zeilen: nicht je Zeile zuzuordnen
        self.assertNotIn("codegeheim", json.dumps(f))
        lang = "--- /dev/null\n+++ b/x\n@@ -0,0 +1,40 @@\n" + ("+" + "a b " * 120 + "\n") * 40
        f = cv.diff_view({"text": lang})["files"][0]
        self.assertEqual((f["withheld"], f["secret"], f["lines"]), (True, "secret", []), "zu lang zum Schwärzen: nur nach Klick")

    def test_boese_eingaben_bleiben_begrenzt(self):
        for text in ("a" * 48000, 'token="' * 2000, "password=" * 1500, (KOPF + "\n") * 300, "://a:" * 3000,
                     ("A" * 70 + "\n") * 600, "\\" * 16000, "'\"" * 8000, "--- a\n+++ b\n@@ -1 +1 @@\n" * 1500,
                     "-----END " + "A" * 48000, ";" * 16000, "token=x;" * 2000):
            f = F()
            start = time.monotonic()
            f.text(text)
            f.card(text)
            f.diff(text)
            self.assertLess(time.monotonic() - start, 15, text[:20])


if __name__ == "__main__":
    unittest.main()
