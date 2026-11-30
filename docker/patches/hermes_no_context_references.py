"""NuOrb-Server: schmaler Patch an Hermes beim Bauen des Images (v0.7.8): keine Auflösung von @-Verweisen.

Hermes ersetzt im Nutzertext @file:, @folder:, @git:, @diff, @staged, @url: und Verweise von Plugins durch deren Inhalt
(agent/context_references.py). Das geschieht vor dem Modellaufruf und ohne Werkzeug, also ohne NuOrbs Regeln. Auch
Texte von Geräten über /v1/runs kommen dort an. So könnte ein Gerät Dateien aus dem Bereich von Hermes lesen lassen,
auch im engen Modus. Einen Schalter dafür hat Hermes nur im Hosted-Modus.
Alle Wege gehen durch preprocess_context_references_async (die synchrone Fassung ruft sie auf). Nach dem Patch gibt sie
den Text immer unverändert und ohne Warnung zurück: keine Datei, kein git, keine URL, kein Plugin. Der Rest der Funktion
bleibt stehen, wird aber nie erreicht.
Der Build bricht ab, wenn die Stelle nicht genau einmal so im Hermes-Code steht (etwa nach einem Hermes-Update): dann
muss der Patch angesehen werden, statt still zu fehlen.
"""
import sys
from pathlib import Path

F = Path(sys.argv[1] if len(sys.argv) > 1 else "/opt/hermes/agent/context_references.py")
OLD = '''    allowed_root: str | Path | None = None, plugins: bool = True,
) -> ContextReferenceResult:
    refs = parse_context_references(message, plugins=plugins)
    if not refs:
        return ContextReferenceResult(message=message, original_message=message)
'''
NEW = '''    allowed_root: str | Path | None = None, plugins: bool = True,
) -> ContextReferenceResult:
    # NuOrb-Patch: @-Verweise nie auflösen, der Text bleibt unverändert (alles darunter wird nie erreicht)
    return ContextReferenceResult(message=message, original_message=message)
    refs = parse_context_references(message, plugins=plugins)
    if not refs:
        return ContextReferenceResult(message=message, original_message=message)
'''
HEAD = "async def preprocess_context_references_async(\n    message: str, *, cwd: str | Path, context_length: int, "
src = F.read_text(encoding="utf-8")
start, pos = src.find(HEAD), src.find(OLD)
if src.count(OLD) != 1 or src.count("def preprocess_context_references_async(") != 1 or start < 0 \
        or src.find("\n", start + len(HEAD)) + 1 != pos:   # die Stelle folgt direkt auf den Kopf dieser Funktion
    sys.exit(f"NuOrb patch: expected block not found exactly once in {F} (Hermes changed?), refusing to build")
out = src.replace(OLD, NEW)
compile(out, str(F), "exec")
F.write_text(out, encoding="utf-8")
print(f"NuOrb patch applied: {F}")
