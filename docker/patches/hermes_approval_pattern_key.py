"""NuOrb-Server: schmaler Patch an Hermes beim Bauen des Images (v0.7.8): Schlüssel von NuOrbs Karten im Ereignis.

Hermes legt den Schlüssel einer Karte als pattern_key ab (tools/approval.py, plugin_rule:<rule_key>). Für die
Ereignisse auf /v1/runs baut PendingControls.register die Karte aber mit einer festen Feldliste neu, dabei fehlt er.
NuOrb kann eine Karte in Aufgaben dann keinem Aufruf zuordnen und gibt nichts frei. Nach dem Patch steht pattern_key
auch dort, aber nur, wenn er genau das Format von NuOrbs Policy-Dienst hat (nuorb_policyd.py, decide und RULE_KEY_RE):
plugin_rule:nuorb:<Werkzeug>:<16 Hexzeichen oder -, Anfang des Argument-Hashs>:<Zeit in ns>
Karten anderer Plugins und Hermes' eigene Karten bleiben, wie sie sind. Hermes entscheidet nie nach diesem Feld: Für
die Antwort zählt nur prompt_id, Sitzungs- und Dauerfreigaben nutzen den Schlüssel aus tools/approval.py.
Geräte und Panel sehen den Schlüssel nicht (nuorb-ui/server.py, panel_chat.py, nuorb_task_redact.py).
Der Build bricht ab, wenn die Stelle nicht genau einmal so im Hermes-Code steht (etwa nach einem Hermes-Update): dann
muss der Patch angesehen werden, statt still zu fehlen.
"""
import sys
from pathlib import Path

F = Path(sys.argv[1] if len(sys.argv) > 1 else "/opt/hermes/gateway/session_pending_controls.py")
OLD = '''            prompt = {'kind': 'approval', 'prompt_id': prompt_id,
                      'execution_generation': generation,
                      'command': _redact_approval_command(data.get('command', '')),
                      'description': _redact_approval_command(data.get('description', '')),
                      'choices': choices}
            if 'edit' in data:
'''
NEW = '''            prompt = {'kind': 'approval', 'prompt_id': prompt_id,
                      'execution_generation': generation,
                      'command': _redact_approval_command(data.get('command', '')),
                      'description': _redact_approval_command(data.get('description', '')),
                      'choices': choices}
            # NuOrb-Patch: Schlüssel der Karte mitgeben, nur im genauen Format von NuOrbs Policy-Dienst
            import re
            nuorb_key = data.get('pattern_key')
            if (isinstance(nuorb_key, str) and len(nuorb_key) <= 260 and re.fullmatch(
                    r'plugin_rule:nuorb:[A-Za-z0-9_.:\\-]{1,200}:(?:[0-9a-f]{16}|-):[0-9]{1,24}', nuorb_key)):
                prompt['pattern_key'] = nuorb_key
            if 'edit' in data:
'''
HEAD = "    def register(self, session_id, route, generation, data, *, timeout_s=None):\n"
NEXT = "    def register_clarify("
src = F.read_text(encoding="utf-8")
if any(src.count(x) != 1 for x in (OLD, HEAD, NEXT)) or not src.index(HEAD) < src.index(OLD) < src.index(NEXT) \
        or "def " in src[src.index(HEAD) + len(HEAD):src.index(OLD)]:   # die Stelle liegt in genau dieser Funktion
    sys.exit(f"NuOrb patch: expected block not found exactly once in {F} (Hermes changed?), refusing to build")
out = src.replace(OLD, NEW)
compile(out, str(F), "exec")
F.write_text(out, encoding="utf-8")
print(f"NuOrb patch applied: {F}")
