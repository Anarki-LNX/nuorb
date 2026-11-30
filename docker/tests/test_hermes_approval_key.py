"""Build-Patch docker/patches/hermes_approval_pattern_key.py: Der Schlüssel einer NuOrb-Karte steht im Ereignis.

Zwei Stufen wie in test_hermes_context_references: am kurzen Ausschnitt unten (läuft immer, auch in der CI) und an der
echten Datei von Hermes v0.23.4, wenn sie lokal liegt (docker/.work oder NUORB_HERMES_SRC), sonst übersprungen."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from _lade import APP, DOCKER, lade, temp_ordner

T = temp_ordner("approval-key")
PATCH = DOCKER / "patches/hermes_approval_pattern_key.py"
HERMES = Path(os.environ.get("NUORB_HERMES_SRC", DOCKER / ".work/hermes023-src/hermes"))
ECHT = HERMES / "gateway/session_pending_controls.py"
pd = lade("nuorb_policyd_approval_key", APP / "nuorb_policyd.py",
          {"HERMES_HOME": str(T), "NUORB_POLICY_RULES": str(T / "rules.json"), "NUORB_POLICY_STATE": str(T / "state")})
PRAEFIX = "plugin_rule:"                      # H:tools/approval.py request_tool_approval
GUT = PRAEFIX + "nuorb:memory:" + "ab" * 8 + ":1796032050565953435"

# Aus Hermes Agent v0.23.4 (Nous Research, MIT), gateway/session_pending_controls.py:19-41
KOPF = "    def register(self, session_id, route, generation, data, *, timeout_s=None):\n"
MITTE = '''        from gateway.run import _redact_approval_command
        with self.events.lock:
            prompt_id = data['request_id']
            choices = ['once', 'deny']
            if data.get('allow_session', True) and not data.get('smart_denied', False):
                choices.append('session')
            if data.get('allow_permanent', True) and not data.get('smart_denied', False):
                choices.append('always')
'''
STELLE = '''            prompt = {'kind': 'approval', 'prompt_id': prompt_id,
                      'execution_generation': generation,
                      'command': _redact_approval_command(data.get('command', '')),
                      'description': _redact_approval_command(data.get('description', '')),
                      'choices': choices}
            if 'edit' in data:
'''
ENDE = '''                prompt['edit'] = deepcopy(data['edit'])
                prompt['choices'] = ['once', 'deny']
            if timeout_s is not None:
                prompt['timeout_s'] = timeout_s
            self.pending[prompt_id] = (route, prompt)
            self.events.publish(session_id, prompt, event_type='approval.request')

    def register_clarify(self, session_id, generation, entry, *, timeout_s=None):
'''
KLASSE = '''from copy import deepcopy
from gateway.session_prompt_hooks import PromptTable
class PendingControls:
    def __init__(self, events):
        self.events, self.pending = events, PromptTable()
        self.remote_responders = {}
'''
AUSSCHNITT = KOPF + MITTE + STELLE + ENDE
LEER = "        pass\n"
QUELLE = KLASSE + AUSSCHNITT + LEER

# Nur was die Datei importiert, ohne Zugriff auf etwas anderes
ERSATZ = {
    "gateway/__init__.py": "", "persistence/__init__.py": "", "persistence/core/__init__.py": "", "tools/__init__.py": "",
    "gateway/run.py": "def _redact_approval_command(t): return t\n",
    "gateway/session_prompt_hooks.py": "class PromptTable(dict): pass\n",
    "persistence/core/errors.py": "class AuthorityRefusal(Exception): pass\n",
    "tools/approval.py": "GERUFEN = []\ndef list_gateway_approvals(route): return [{'request_id': 'r1'}]\n"
                         "def resolve_gateway_approval(route, choice, *, request_id):\n"
                         "    GERUFEN.append((route, choice, request_id))\n    return True\n",
}
# Liest die Karten (JSON-Liste) und schreibt je Karte das veröffentlichte Ereignis. „antwort“ beantwortet sie auch.
LAUF = '''
import contextlib, json, sys
sys.path.insert(0, sys.argv[1])
from gateway.session_pending_controls import PendingControls
class Events:
    lock = contextlib.nullcontext()
    def publish(self, sid, payload, *, event_type): out.append([event_type, dict(payload)])
alle = []
for data in json.load(sys.stdin):
    out = []
    c = PendingControls(Events())
    c.register("s", "weg", 3, {"request_id": "r1", "command": "<memory>", "description": "d", **data}, timeout_s=5)
    if sys.argv[2:] == ["antwort"]:
        import tools.approval as ta
        ta.GERUFEN.clear()
        c.respond("s", 3, "r1", {"choice": "once"})
        out.append(ta.GERUFEN[:])
    alle.append(out)
print(json.dumps(alle))
'''
UNGUELTIG = {
    "falsches Präfix": "plugin_rule:andere:memory:" + "ab" * 8 + ":1", "ohne plugin_rule": GUT[len(PRAEFIX):],
    "nur Präfix": "plugin_rule:nuorb:", "anderes davor": "x" + GUT, "Leerzeichen davor": " " + GUT,
    "Zeilenumbruch am Ende": GUT + "\n", "Zeilenumbruch darin": GUT.replace("memory", "mem\nory"),
    "zusätzliche Zeichen": GUT + "x", "zusätzliches Feld": GUT + ":x", "Hash zu kurz": GUT.replace("ab" * 8, "ab" * 7),
    "Hash zu lang": GUT.replace("ab" * 8, "ab" * 9), "Hash groß": GUT.replace("ab" * 8, "AB" * 8),
    "voller Hash": GUT.replace("ab" * 8, "ab" * 32), "Hash nur Striche": GUT.replace("ab" * 8, "--"),
    "ohne Zeit": GUT.rsplit(":", 1)[0] + ":", "Zeit zu lang": GUT + "0" * 10, "andere Ziffern": GUT[:-1] + "٣",
    "ohne Werkzeug": GUT.replace("memory", ""), "Werkzeug mit Umlaut": GUT.replace("memory", "gedächtnis"),
    "Werkzeug mit Leerzeichen": GUT.replace("memory", "mem ory"), "zu lang": GUT.replace("memory", "m" * 201),
    "Befehlsmuster": "rm_recursive", "leer": "", "null": None, "Zahl": 5, "Liste": [GUT], "Objekt": {GUT: GUT}, "wahr": True,
}


def patche(datei: Path):
    return subprocess.run([sys.executable, "-I", "-B", str(PATCH), str(datei)], capture_output=True, text=True, timeout=30)


class Basis(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="p-", dir=T))
        for name, text in ERSATZ.items():
            p = self.dir / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        self.ziel = self.dir / "gateway/session_pending_controls.py"

    def karten(self, daten, *arg):
        r = subprocess.run([sys.executable, "-I", "-B", "-c", LAUF, str(self.dir), *arg], input=json.dumps(daten),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def wirkt(self):
        """Nach dem Patch: gültige Schlüssel stehen im Ereignis, sonst ist es genau wie vorher."""
        gueltig = [GUT, GUT.replace("ab" * 8, "-"), GUT.replace("memory", "mcp__nuorb__name_setzen"),
                   GUT.replace("memory", "m" * 200)]
        rest = {"pattern_keys": [GUT], "extra": 1}
        faelle: list[dict] = [*({"pattern_key": k, **rest} for k in gueltig),
                              *({"pattern_key": k, **rest} for k in UNGUELTIG.values()),
                              dict(rest), {"allow_permanent": False}, {"smart_denied": True}, {"edit": {"path": "a"}}]
        vorher = self.karten(faelle)
        p = patche(self.ziel)
        self.assertEqual(p.returncode, 0, p.stderr)
        nachher = self.karten(faelle)
        for (alt,), (neu,), fall in zip(vorher, nachher, faelle, strict=True):
            self.assertNotIn("pattern_key", alt[1], "altes Verhalten: Feld fehlt")
            soll = {**alt[1], **({"pattern_key": fall["pattern_key"]} if fall.get("pattern_key") in gueltig else {})}
            self.assertEqual(neu, ["approval.request", soll], fall)
            self.assertNotIn("pattern_keys", neu[1])


class Stelle(Basis):
    def datei(self, text):
        self.ziel.write_text(text, encoding="utf-8")
        return self.ziel

    def test_genau_einmal_und_nur_eigene_schluessel(self):
        p = self.datei(QUELLE)
        self.wirkt()
        self.assertEqual(p.read_text(encoding="utf-8").count("NuOrb-Patch"), 1)
        self.assertNotEqual(patche(p).returncode, 0)                         # nie doppelt

    def test_abbruch_ohne_aenderung(self):
        andere = AUSSCHNITT.replace("def register(", "def anders(").replace("def register_clarify(", "def noch(") + LEER
        clarify = "    def register_clarify(self):\n" + LEER
        faelle = {"keine Stelle": KLASSE, "zwei Stellen": QUELLE + AUSSCHNITT + LEER,
                  "zweite Stelle in anderer Funktion": QUELLE + andere,
                  "Stelle nur in anderer Funktion": KLASSE + andere,
                  "Stelle in der Funktion danach": KLASSE + KOPF + LEER + andere + clarify,
                  "Stelle vor der Funktion": KLASSE + andere + KOPF + LEER + clarify,
                  "anderer Kopf": QUELLE.replace(KOPF, "    def register(self, session_id, route, generation, data):\n"),
                  "geändertes Feld": QUELLE.replace("'choices': choices}", "'choices': choices, 'neu': 1}"),
                  "schon mit pattern_key": QUELLE.replace("            if 'edit' in data:\n",
                                                          "            prompt['pattern_key'] = 1\n            if 'edit' in data:\n"),
                  "danach kein gültiges Python": QUELLE + "  kaputt(\n"}
        for name, text in faelle.items():
            with self.subTest(name):
                p = self.datei(text)
                r = patche(p)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(p.read_text(encoding="utf-8"), text)
                if "Python" not in name:
                    self.assertIn("refusing to build", r.stderr)

    def test_dockerfile_wendet_ihn_an(self):
        d = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
        ziel = "/opt/hermes/gateway/session_pending_controls.py"
        for teil in ("COPY patches/hermes_approval_pattern_key.py /tmp/hermes_approval_pattern_key.py",
                     f"RUN /opt/hermes/.venv/bin/python /tmp/hermes_approval_pattern_key.py {ziel}", f"-m py_compile {ziel}",
                     "/opt/hermes/gateway/__pycache__/session_pending_controls.*.pyc"):
            self.assertEqual(d.count(teil), 1, teil)
        label = next(z for z in d.splitlines() if "org.nuorb.hermes.modified=" in z)
        for text in (label, (DOCKER / "licenses/THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")):
            self.assertIn("gateway/session_pending_controls.py", text)
            self.assertIn("/usr/share/doc/nuorb/patches/hermes_approval_pattern_key.py", text)


class Format(Basis):
    def test_schluessel_des_policy_dienstes(self):
        """Das Format im Patch passt zu dem rule_key, den der Policy-Dienst wirklich ausgibt."""
        store = pd.Store(self.dir / "state")
        store.prepare()
        regeln = self.dir / "rules.json"
        regeln.write_text(json.dumps({"rules": [{"match": "*", "level": "confirm"}]}))
        keys = []
        for tool, args in (("memory", {"action": "add", "content": "x"}), ("mcp__smarthome_schalten__licht", {"an": True}),
                           ("x" * 200, {}), ("web_search", None)):          # None: ohne Hash, also „-“
            r = pd.handle({"op": "pre", "payload": {"tool_name": tool, "tool_input": args, "session_id": "nuorb-ui-u-1"}},
                          store, rules_path=regeln, mode_path=self.dir / "mode.json")
            keys.append(r["directive"]["rule_key"])
            self.assertTrue(pd.RULE_KEY_RE.fullmatch(keys[-1]))
        self.assertEqual([k.split(":")[2] for k in keys[2:]], [pd.args_hash({})[:16], "-"])
        self.ziel.write_text(QUELLE, encoding="utf-8")
        self.assertEqual(patche(self.ziel).returncode, 0)
        aus = self.karten([{"pattern_key": PRAEFIX + k} for k in keys])
        self.assertEqual([ev[0][1].get("pattern_key") for ev in aus], [PRAEFIX + k for k in keys])

    def test_aufgaben_erwarten_dasselbe_praefix(self):
        self.assertIn(f'CARD_PREFIX = "{PRAEFIX}"', (APP / "tasks_api.py").read_text(encoding="utf-8"))


@unittest.skipUnless(ECHT.is_file(), "Hermes-Quelltext liegt hier nicht (nur lokal)")
class EchteDatei(Basis):
    def setUp(self):
        super().setUp()
        self.ziel.write_bytes(ECHT.read_bytes())

    def test_vorher_fehlt_das_feld_nachher_steht_es_da(self):
        self.wirkt()

    def test_die_antwort_haengt_nicht_am_schluessel(self):
        self.assertEqual(patche(self.ziel).returncode, 0)
        mit, ohne = self.karten([{"pattern_key": GUT}, {}], "antwort")
        self.assertEqual(mit[-1], [["weg", "once", "r1"]])
        self.assertEqual(mit[1:], ohne[1:])

    def test_ausschnitt_und_praefix_stammen_aus_hermes(self):
        self.assertEqual(ECHT.read_text(encoding="utf-8").count(AUSSCHNITT), 1)
        self.assertIn(f'pattern_key=f"{PRAEFIX}{{rule_key}}"', (HERMES / "tools/approval.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
